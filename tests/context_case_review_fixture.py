"""Controlled model replies derived from the exact synthetic dispatch."""
import json
from types import SimpleNamespace


def leaves(value, path=""):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from leaves(child, path + "/" + key.replace("~", "~0").replace("/", "~1"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from leaves(child, path + "/" + str(index))
    elif isinstance(value, str) and value:
        yield path, value


def context_reply(messages, *, classify):
    payload = json.loads(messages[-1]["content"])
    sources = payload["sources"]
    result = classify(sources, payload["stage"])
    findings = []
    if result:
        kind, premise, consequence, evidence = result
        task_field = next(key for key in sources["passport"] if key.partition(" ")[0] == "12")
        path, quote = next(leaves(sources["passport"][task_field], "/passport/" + task_field))
        findings.append({
            "kind": kind, "requirement": {"path": path, "quote": quote[:200]}, "premise": premise,
            "consequence": consequence, "evidence": evidence,
            "checked": ["/context", "/selection"], "alternatives": ["Проверена область условий из паспорта"],
        })
    return SimpleNamespace(content=json.dumps({"findings": findings}, ensure_ascii=False),
                           sent={"model": "controlled-review-fixture", "messages": messages})


def fragment(sources, root, text):
    return next(({"path": path, "quote": text} for path, value in leaves(sources[root], "/" + root)
                 if text in value), None)
