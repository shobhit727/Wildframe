"""Just enough of IAM's condition logic to evaluate the Deny statements offline.

This is a model, not AWS. Missing-key behaviour follows the IAM user guide
("IAM JSON policy elements: Condition operators"): positive operators do not
match, negated operators match, ...IfExists matches, Null tests presence.
"""

from __future__ import annotations

from fnmatch import fnmatchcase

_NEGATED = ("StringNotEquals", "StringNotLike", "ArnNotLike")


def _list(value):
    return value if isinstance(value, list) else [value]


def _matches(operator: str, expected, actual) -> bool:
    if operator == "Null":
        return (actual is None) == (str(_list(expected)[0]).lower() == "true")
    if operator.endswith("IfExists"):
        operator = operator.removesuffix("IfExists")
        if actual is None:
            return True
    if actual is None:
        return operator in _NEGATED
    values = [str(v) for v in _list(expected)]
    actual = str(actual)
    if operator == "StringEquals":
        return actual in values
    if operator == "StringNotEquals":
        return actual not in values
    if operator in ("StringLike", "ArnLike"):
        return any(fnmatchcase(actual, v) for v in values)
    if operator in ("StringNotLike", "ArnNotLike"):
        return not any(fnmatchcase(actual, v) for v in values)
    if operator == "Bool":
        return actual.lower() == values[0].lower()
    if operator == "NumericGreaterThan":
        return float(actual) > float(values[0])
    if operator == "NumericLessThan":
        return float(actual) < float(values[0])
    raise ValueError(f"unknown operator {operator}")


def denied_by(statements: list[dict], action: str, resource: str, context: dict) -> list[str]:
    """Sids of the Deny statements that refuse the request."""
    hits = []
    for statement in statements:
        if statement["Effect"] != "Deny":
            continue
        if "NotAction" in statement:
            if any(fnmatchcase(action, a) for a in _list(statement["NotAction"])):
                continue
        elif not any(fnmatchcase(action, a) for a in _list(statement["Action"])):
            continue
        if "NotResource" in statement:
            if any(fnmatchcase(resource, r) for r in _list(statement["NotResource"])):
                continue
        elif not any(fnmatchcase(resource, r) for r in _list(statement["Resource"])):
            continue
        if all(
            _matches(operator, expected, context.get(key))
            for operator, pairs in statement.get("Condition", {}).items()
            for key, expected in pairs.items()
        ):
            hits.append(statement["Sid"])
    return hits
