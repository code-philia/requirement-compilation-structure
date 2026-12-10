"""Common instructions for reading frontend screenshot evidence."""

SCREENSHOT_GUIDANCE = """
When screenshots are supplied, read them alongside the current requirement and scenarios.
Use the attachment ID, reference and any caption to identify the page, relevant region
and visible state. A shared_layout.reference image is evidence for shared chrome.
Use its business content only if shared_layout.reference_also_for_requirement is true.

- Structure: scan from the viewport inward. Identify the persistent app header or
  sidebar, page-local navigation, business content and overlays. Within a region,
  preserve meaningful nesting, order and alignment. For menus, identify orientation,
  group/submenu boundaries and the active item. Position alone is weak evidence of
  sharing. Use the visible hierarchy, scenarios and accepted shared regions together.
- Content: read legible headings, menu and tab labels, field labels, table headers,
  button text and feedback in the source language. Notice meaningful row actions,
  control groups and pagination. Treat sample rows, names, counts and account values
  as dynamic examples. Leave uncertain text, icons and cropped content unresolved
  unless corroborated by the requirement or other views.
- States: compare views of the same page. Keep the base page and distinguish active
  tabs, expanded menus, drawers, dialogs and visible feedback as states. For an
  overlay, identify its title, content, actions and the region behind it. Infer its
  opening action or navigation target only when supported by scenarios or source
  metadata. Use requirements and API contracts for behavior and data.

Carry the relevant observations into the task output using its existing format.
"""
