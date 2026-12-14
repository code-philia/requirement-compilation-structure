"""Route cross-feature UI rules to their business owners without moving scenario steps."""

SCOPE_RULE = """
The current leaf owns its scenarios, assigned elements, triggers and API effects.
For shared navigation, the current scope covers the shell, route links and shared behavior.
Listing a destination does not assign its entire business workflow to the shell.
Apply incoming rules to this feature only. For outgoing rules
keep shared behavior and the current scenario's use here. Each listed owner handles
its own application of the rule. Never defer an explicit local step or API action.
Missing required contracts are design conflicts. Do not invent endpoints.
"""


def assign_rules(tree, framework, rid, proposal):
    """Accept only verbatim clauses and other real leaf owners. Repairs retain prior links."""
    links = dict(framework.get("application_rules", {}))
    rules = dict(links.get(rid, {}))
    source = tree.requirements[rid]["description"]
    assignments = proposal.get("application_rules", [])
    if not isinstance(assignments, list):
        raise ValueError("application_rules must be a list")
    for item in assignments:
        if not isinstance(item, dict) or set(item) != {"quote", "owners"}:
            raise ValueError("Each application rule needs quote and owners")
        quote, owners = item["quote"], item["owners"]
        if not isinstance(quote, str) or not quote.strip() or quote not in source:
            raise ValueError("Quote an exact clause of this requirement description")
        if not isinstance(owners, list) or not owners or any(
            not isinstance(owner, str) or owner == rid or owner not in tree.leaves for owner in owners
        ):
            raise ValueError("Use other leaf IDs from feature_owners for each rule")
        rules[quote] = list(dict.fromkeys([*rules.get(quote, []), *owners]))
    if rules:
        links[rid] = rules
    return links


def rule_context(ui, rid, *, key="application_rules"):
    links = ui.get("application_rules", {})
    incoming = [{"source": source, "quote": quote}
                for source, rules in links.items() for quote, owners in rules.items() if rid in owners]
    outgoing = links.get(rid, {})
    if not incoming and not outgoing:
        return {}
    return {key: {"incoming": incoming, "outgoing": outgoing}}
