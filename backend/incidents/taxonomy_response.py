"""Normalize Taxonomy API responses for storage and display."""

TAXONOMY_COLORS = ["#e84a5f", "#f39c35", "#f1c40f", "#73d055", "#20bf6b", "#25b7c7", "#3498db", "#5267df", "#8e5bd9", "#d63cc4"]


def normalize_taxonomy(result):
    if not isinstance(result, dict):
        return {"taxonomy": {"clusters": []}, "assignments": [], "metadata": {}}

    taxonomy = result.get("taxonomy")
    taxonomy = taxonomy if isinstance(taxonomy, dict) else {}
    clusters = taxonomy.get("clusters") or result.get("taxonomy_rows") or []
    metadata = result.get("metadata") or result.get("meta") or {}
    metadata = metadata if isinstance(metadata, dict) else {}

    return {
        **result,
        "taxonomy": {
            **taxonomy,
            "clusters": [
                {**row, "name_th": row.get("name_th") or row.get("cluster_name_th")}
                for row in clusters if isinstance(row, dict)
            ],
        },
        "metadata": {**metadata, "gemini_model": metadata.get("gemini_model") or metadata.get("model")},
        "assignments": [row for row in (result.get("assignments") or []) if isinstance(row, dict)],
    }


def matched_assignments(result, incident_ids):
    cluster_ids = {str(cluster.get("cluster_id", index)) for index, cluster in enumerate(result["taxonomy"]["clusters"])}
    seen = set()
    for item in result["assignments"]:
        incident_id = str(item.get("id", item.get("case_id")))
        if incident_id in incident_ids and incident_id not in seen and str(item.get("cluster_id")) in cluster_ids:
            seen.add(incident_id)
            yield incident_id, item


def store_taxonomy(run, result, incidents, assignments):
    categories = {}
    for index, cluster in enumerate(result["taxonomy"]["clusters"]):
        cluster_id = str(cluster.get("cluster_id", index))
        if cluster_id in categories:
            continue
        categories[cluster_id] = run.categories.create(
            external_cluster_id=cluster_id,
            name=str(cluster.get("name_th") or cluster.get("name") or f"กลุ่ม {index + 1}"),
            description=str(cluster.get("description_th") or cluster.get("description") or ""),
            color=TAXONOMY_COLORS[index % len(TAXONOMY_COLORS)],
        )
    for incident_id, item in assignments:
        run.classifications.create(
            incident=incidents[incident_id],
            category=categories[str(item["cluster_id"])],
            confidence=item.get("confidence"),
            x=item.get("x"),
            y=item.get("y"),
            source_text=str(item.get("content") or item.get("problem") or ""),
        )
