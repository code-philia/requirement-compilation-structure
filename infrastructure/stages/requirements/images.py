"""Resolve legacy images and published bundle UI screenshots without rewriting YAML."""

import base64
import hashlib
from io import BytesIO
import json
import mimetypes
from pathlib import Path
import re

from PIL import Image, ImageOps

REFERENCE = re.compile(r"\\ref\[image\]\(([^)]+)\)")
FORMATS = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def requirement_nodes(root):
    yield root
    for child in root.get("children", []) or []:
        yield from requirement_nodes(child)


def node_images(node):
    """Normalize only image metadata; keep other structured evidence untouched."""
    description = node.get("description", {})
    if not isinstance(description, dict):
        return []
    images = []
    for field in ("image", "ui"):
        entries = description.get(field, [])
        if not isinstance(entries, list):
            raise ValueError(f"{node.get('id')}: description.{field} must be a list")
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError(f"{node.get('id')}: description.{field} entries must be objects")
            reference = entry.get("reference")
            if not isinstance(reference, str) or not reference.strip():
                raise ValueError(f"{node.get('id')}: description.{field} requires an image reference")
            if field == "image" and REFERENCE.fullmatch(reference):
                images.append(dict(entry))
                continue
            if not isinstance(entry.get("id"), str) or not entry["id"].strip():
                raise ValueError(f"{node.get('id')}: description.{field} requires an image ID")
            record = {**entry, "source_field": field}
            if field == "ui":
                if not isinstance(entry.get("name"), str) or not entry["name"].strip():
                    raise ValueError(f"{node.get('id')}: description.ui requires a page name")
                # This is a page hint, never a new route or a page for each capture.
                record["page"] = entry["name"]
            images.append(record)
    return images


def input_file(input_dir, reference):
    """Require a portable input-relative file, including through symlinks."""
    root = Path(input_dir).resolve()
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError("Image reference must be a nonempty relative path")
    portable = reference.replace("\\", "/")
    if ":" in portable or Path(portable).is_absolute():
        raise ValueError(f"Image reference must be input-relative: {reference}")
    target = (root / portable).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise ValueError(f"Missing image or image escapes input: {reference}")
    return target


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise ValueError(f"Cannot read image metadata {path}: {error}") from error


def build_image_catalog(root, input_dir):
    """Validate referenced screenshots, optional published index and ID associations.

    Names/page hints belong to each requirement use; shared capture IDs may have
    different labels when their screenshot content is identical.
    Only screenshot records in index.json are consumed. Routes, states, recipes,
    ER, permissions, processes and seed data are outside this parser's scope.
    """
    input_dir = Path(input_dir).resolve()
    nodes = list(requirement_nodes(root))
    definitions = [(node, image) for node in nodes for image in node_images(node)]
    published = None
    index_path = input_dir / "reference/ui/index.json"
    if any(image.get("source_field") == "ui" for _, image in definitions) and index_path.exists():
        index = read_json(input_file(input_dir, "reference/ui/index.json"))
        if not isinstance(index, dict) or index.get("schema_version") != 2:
            raise ValueError("UI screenshot index must have schema_version=2")
        captures = index.get("captures")
        if not isinstance(captures, list):
            raise ValueError("UI screenshot index requires a captures list")
        published = {}
        for capture in captures:
            if not isinstance(capture, dict) or not isinstance(capture.get("id"), str):
                raise ValueError("Invalid capture in UI screenshot index")
            if capture["id"] in published:
                raise ValueError(f"Duplicate published capture ID: {capture['id']}")
            published[capture["id"]] = capture
    images, requirements, hashes, bindings = {}, {}, {}, {}
    for node, image in definitions:
        if REFERENCE.fullmatch(image["reference"]):
            continue
        source = input_file(input_dir, image["reference"])
        if mimetypes.guess_type(source.name)[0] not in FORMATS:
            raise ValueError(f"Unsupported image format: {image['reference']}")
        if source not in hashes:
            hashes[source] = hashlib.sha256(source.read_bytes()).hexdigest()
        record = {**image, "reference": source.relative_to(input_dir).as_posix(), "sha256": hashes[source]}
        iid = record["id"]
        if image.get("source_field") == "ui" and published is not None:
            capture = published.get(iid)
            if capture is None or capture.get("status") != "complete":
                raise ValueError(f"UI capture {iid} is missing or incomplete in index.json")
            files = capture.get("files")
            screenshot = files.get("screenshot") if isinstance(files, dict) else None
            if not isinstance(screenshot, dict):
                raise ValueError(f"UI capture {iid} has invalid screenshot metadata")
            indexed = input_file(input_dir, screenshot.get("path"))
            if indexed != source or screenshot.get("sha256") != record["sha256"]:
                raise ValueError(f"UI capture {iid} screenshot path or SHA256 does not match index.json")
        previous = images.get(iid)
        # A capture identifies screenshot evidence, not a unique page/requirement.
        # Exporters legitimately give a reused screenshot different local names.
        # Keep the first canonical file and preserve every requirement's metadata.
        if previous and previous["sha256"] != record["sha256"]:
            raise ValueError(f"Conflicting screenshot content for image ID {iid}: "
                f"{previous['reference']} versus {record['reference']} (requirement {node['id']})")
        if previous is None:
            images[iid] = {**record, "usages": []}
        usage = {**record, "requirement": node["id"]}
        if usage not in images[iid]["usages"]:
            images[iid]["usages"].append(usage)
        bindings.setdefault(node["id"], {}).setdefault(iid, record)
        requirements.setdefault(node["id"], [])
        if iid not in requirements[node["id"]]:
            requirements[node["id"]].append(iid)
    for node in nodes:
        direct = {key: value for key, value in node.items() if key != "children"}
        refs = REFERENCE.findall(json.dumps(direct, ensure_ascii=False))
        for iid in refs:
            if iid not in images:
                raise ValueError(f"{node.get('id')}: unknown image reference {iid}")
            requirements.setdefault(node["id"], [])
            if iid not in requirements[node["id"]]:
                requirements[node["id"]].append(iid)
    return {"images": images, "requirements": requirements, "bindings": bindings}


def compress_image(data, mime, *, max_size=2048, quality=85):
    """Resize static references and encode JPEG, retaining smaller originals."""
    with Image.open(BytesIO(data)) as source:
        if getattr(source, "is_animated", False):
            return data, mime
        image = ImageOps.exif_transpose(source)
        original_size = image.size
        image.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
        # Composite transparency against white so transparent UI text stays readable.
        rgba = image.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        buffer = BytesIO()
        output_quality = quality if max(original_size) > max_size else max(quality, 85)
        rgb.save(buffer, format="JPEG", quality=output_quality, subsampling=0)
        compressed = buffer.getvalue()
        if len(compressed) < len(data) or image.size != original_size:
            return compressed, "image/jpeg"
    return data, mime


def compress_references(catalog, input_dir):
    """Compress one representative per screenshot name at full quality.

    Later distinct screenshots with the same nonempty name use a smaller image profile.
    Identical screenshot bytes still share one encoded payload regardless of reference.
    """
    by_digest, result, name_counts = {}, {}, {}
    for record in catalog["images"].values():
        reference, digest = record["reference"], record["sha256"]
        if reference in result:
            continue
        name = record.get("name", "")
        name_key = name.strip().casefold() if isinstance(name, str) else ""
        repeated_name = bool(name_key and name_counts.get(name_key, 0))
        if name_key:
            name_counts[name_key] = name_counts.get(name_key, 0) + 1
        if digest not in by_digest:
            original = input_file(input_dir, reference).read_bytes()
            if repeated_name:
                data, mime = compress_image(original, mimetypes.guess_type(reference)[0],
                                            max_size=1600, quality=80)
            else:
                data, mime = compress_image(original, mimetypes.guess_type(reference)[0])
            by_digest[digest] = {"sha256": digest, "mime": mime, "original_bytes": len(original),
                "bytes": len(data), "data": base64.b64encode(data).decode("ascii")}
        result[reference] = by_digest[digest]
    return result


def read_compressed(arc_dir):
    """Stored compressed screenshots keyed by reference; empty when initialization has not produced them."""
    try:
        stored = json.loads((Path(arc_dir) / "compressed_images.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def attach_images(stored, records):
    """Image-input attachments for screenshot records."""
    result, seen = [], set()
    for record in records.values() if isinstance(records, dict) else records:
        if not isinstance(record, dict):
            continue
        reference = record.get("reference")
        item = stored.get(reference)
        if reference in seen or not isinstance(item, dict) or "data" not in item:
            continue
        seen.add(reference)
        result.append({"id": record.get("id", reference), "reference": reference,
            "mime": item["mime"], "data": item["data"]})
    return result


def requirement_image_records(tree, rid):
    """Resolve screenshots declared on a leaf or cited by its requirement/scenario text."""
    node = tree.raw[rid]
    records = node_images(node)
    legacy = node.get("images") or {}
    records.extend(legacy.values() if isinstance(legacy, dict) else legacy)
    refs = set(REFERENCE.findall(json.dumps({key: value for key, value in node.items()
                                             if key != "children"}, ensure_ascii=False)))
    if refs:
        records.extend(record for owner in tree.raw.values() for record in node_images(owner)
                       if record.get("id") in refs)
    return records
