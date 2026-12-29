"""Example collection-owned renderer."""


def render(records, config, repo_root):
    lines = ["| Well | Depth (ft) |", "|---|---:|"]
    lines += [f"| {r['title']} | {(r.get('facts') or {}).get('depth_ft', '')} |" for r in records]
    return "\n".join(lines)


RENDERERS = {"well_depth_summary": {"render": render, "requires": ("catalog",)}}
