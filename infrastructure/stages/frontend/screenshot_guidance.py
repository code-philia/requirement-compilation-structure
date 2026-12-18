"""Screenshot inputs and reading guidance shared by frontend stages."""

from infrastructure.stages.requirements.images import requirement_image_records


def shared_layout_image_records(tree, app_shell, current_records):
    """Resolve extra layout evidence from the requirement that introduced the shell."""
    if reference := app_shell.get("reference"):
        records = [{"reference": reference}]  # Legacy artifacts stored one selected path.
    elif (owner := app_shell.get("requirement_id")) in tree.raw:
        records = requirement_image_records(tree, owner)
    else:
        return []
    current_references = {record.get("reference") for record in current_records}
    return [record for record in records if record.get("reference") not in current_references]


SCREENSHOT_GUIDANCE = """
When screenshots are supplied, read them alongside the current requirement and scenarios.
The compiler attaches the current requirement's screenshots. For each image, identify
the page, region and visible state relevant to the current Given/When/Then. Different
images may show different steps, views of the same page, or unrelated background regions.
Combine the relevant parts across images. Skip business content outside the requirement.
Images listed in shared_layout.layout_only_images are additional evidence for shared
chrome. Use those images only to understand the shared layout.

- Structure: scan from the viewport inward. Identify the persistent app header or
  sidebar, page-local navigation, business content and overlays. Within a region,
  preserve meaningful nesting, order and alignment. For menus, identify orientation,
  group/submenu boundaries and the active item. Position alone is weak evidence of
  sharing. Use the visible hierarchy, scenarios and accepted shared regions together.
- Appearance: match the reference's visual style at the corresponding viewport and
  state. Preserve proportions, density, spacing, typography, colors, borders, icons
  and emphasis where visible. Adapt shared React components and CSS to that evidence.
  Use reference text and hierarchy to resolve ambiguous appearance, and keep explicit
  written component types, roles and behaviors when the image suggests a different one.
- Content: read legible headings, menu and tab labels, field labels, table headers,
  button text and feedback in the source language. Notice meaningful row actions,
  control groups and pagination. Treat sample rows, names, counts and account values
  as dynamic examples. Leave uncertain text, icons and cropped content unresolved
  unless corroborated by the requirement or other views.
- States: compare views of the same page. Keep the base page and distinguish active
  tabs, expanded menus, drawers, dialogs and visible feedback as states. For an
  overlay, identify its title, content, actions and the region behind it. Infer its
  opening action from matching labels, controls and before/after states. Treat clear
  in-scope controls as functional even if prose omits the gesture. For example, a row
  edit action and a populated dialog imply opening the selected record and binding its
  values. Preserve evidenced save and cancel paths. Avoid guessing unrelated destinations,
  permissions or storage rules from incidental icons or example data.

Carry the relevant observations into the task output using its existing format.
"""
