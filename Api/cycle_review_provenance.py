"""Адреса полей сохранённого профиля для рендеринга внутреннего отчёта."""

SECTIONS = {
    "organization_context": "organization",
    "role_profile": "role",
    "user_context": "participant",
}


def pointer(*parts):
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def fields(node, path=()):
    if isinstance(node, dict) and node:
        for key, value in node.items():
            yield from fields(value, (*path, key))
    else:
        yield path, node
