"""Pure catalog projection used to verify versioned historical publications."""
def _rank(candidates: list[dict], uncovered: set[str], target_meta: dict[str,dict]) -> list[dict]:
    def key(item):
        contribution=set(item["contribution_target_ids"]) & uncovered
        skills={target_meta[x]["skill_id"].split('.')[0] for x in contribution}
        return (-len(contribution),-len(skills),item["planned_max_minutes"],item["case_id"],item["case_version"])
    return sorted((x for x in candidates if x["eligible"] and set(x["contribution_target_ids"]) & uncovered),key=key)


def ranked_route(catalog: list[dict], targets: list[dict]) -> tuple[list[dict], set[str]]:
    metadata = {item["indicator_id"]: item for item in targets}
    route, uncovered = [], set(metadata)
    while ranked := _rank(catalog, uncovered, metadata):
        chosen = ranked[0]
        contribution = sorted(set(chosen["contribution_target_ids"]) & uncovered)
        route.append({**chosen, "purpose_target_ids": contribution,
                      "duration_source": "M5 CaseVersion planned range", "conditional": True, "reserve_for": []})
        uncovered.difference_update(contribution)
    return route, uncovered
