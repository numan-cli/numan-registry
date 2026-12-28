"""Render Markdown summaries for platform-proof coverage reports."""

from __future__ import annotations


def _format_percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}%"


def _delta(value: int) -> str:
    return f"{value:+d}"


def _table(entries: list[dict], *, include_reason: bool = False) -> list[str]:
    if not entries:
        return []
    if include_reason:
        lines = [
            "| Package | Version | Target | Reason |",
            "|---|---|---|---|",
        ]
        for entry in entries:
            lines.append(
                "| "
                + entry["package"]
                + " | "
                + entry["version"]
                + " | "
                + entry["target"]
                + " | "
                + str(entry.get("reason") or "")
                + " |"
            )
        return lines
    lines = [
        "| Package | Version | Target | Proof Nu | Proof platform |",
        "|---|---|---|---|---|",
    ]
    for entry in entries:
        lines.append(
            "| "
            + entry["package"]
            + " | "
            + entry["version"]
            + " | "
            + entry["target"]
            + " | "
            + str(entry.get("proof_nu_version") or "—")
            + " | "
            + str(entry.get("proof_platform") or "—")
            + " |"
        )
    return lines


def _render_coverage(head: dict) -> list[str]:
    totals = head["totals"]
    lines = [
        "A target is covered only when a proof record for that platform has a "
        "passing result, at least one non-empty lifecycle command, and a Nu "
        "version that satisfies the version's claimed `nu_version` range. "
        "Single-URL artifacts are counted once as platform-independent. Yanked "
        "and unmapped targets are kept out of the coverage percentage.",
        "",
        "## Current coverage",
        "",
        f"**{totals['covered_targets']} / "
        f"{totals['covered_targets'] + totals['missing_targets']}** active mapped "
        f"targets covered (**{_format_percent(totals['coverage_percent'])}**); "
        f"**{totals['missing_targets']}** missing, "
        f"**{totals['yanked_targets']}** yanked, and "
        f"**{totals['unmapped_targets']}** unmapped artifact targets.",
        "",
        "| Platform | Published | Covered | Missing | Yanked | Coverage |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for target, values in head["by_platform"].items():
        lines.append(
            f"| {target} | {values['published']} | {values['covered']} | "
            f"{values['missing']} | {values['yanked']} | "
            f"{_format_percent(values['coverage_percent'])} |"
        )
    lines.append("")
    if totals["unmapped_targets"]:
        lines.extend(
            [
                "Unmapped targets use artifact triples outside the supported proof "
                "target map; they are reported separately and are not counted as "
                "covered or missing.",
                "",
            ]
        )
    return lines


def _render_drift_summary(drift: dict) -> list[str]:
    if drift.get("base_missing"):
        return [
            "No base index exists at the comparison revision; all current "
            "targets are reported as new."
        ]
    delta = drift["coverage_delta"]
    return [
        f"Coverage delta: covered **{_delta(delta['covered_targets'])}**, "
        f"missing **{_delta(delta['missing_targets'])}**, "
        f"yanked **{_delta(delta['yanked_targets'])}**, "
        f"unmapped **{_delta(delta['unmapped_targets'])}**.",
    ]


def _render_change_section(
    title: str, entries: list[dict], include_reason: bool
) -> list[str]:
    if not entries:
        return []
    return [
        f"### {title} ({len(entries)})",
        "",
        *_table(entries, include_reason=include_reason),
        "",
    ]


def _render_change_sections(drift: dict) -> list[str]:
    sections = (
        ("Newly covered", drift["newly_covered"], False),
        ("Newly missing", drift["newly_missing"], True),
        ("Newly yanked", drift["newly_yanked"], True),
        ("Added targets", drift["added_targets"], False),
        ("Removed targets", drift["removed_targets"], False),
    )
    return [
        line
        for title, entries, include_reason in sections
        for line in _render_change_section(title, entries, include_reason)
    ]


def _render_drift(report: dict) -> list[str]:
    base = report["base"]
    drift = report["drift"]
    lines = ["## Drift", ""]
    if base is None:
        lines.append(
            "No base index was supplied, so this run records the current "
            "snapshot only. Pass `--base-index` to compare revisions or "
            "`--base-missing` to report every current target as new."
        )
        return lines
    if not drift["changed"] and not drift.get("base_missing"):
        lines.append("No platform-proof coverage drift detected.")
        return lines
    lines.extend(_render_drift_summary(drift))
    lines.extend(
        [
            "",
            *_render_change_sections(drift),
            "`newly missing` means a covered target became missing; a covered "
            "target that became yanked appears under `Newly yanked`, and a "
            "removed target appears under `Removed targets`. The JSON artifact "
            "has the complete per-target state and reasons.",
        ]
    )
    return lines


def render_markdown(report: dict) -> str:
    head = report["head"]
    lines = [
        "# Platform-proof coverage audit",
        "",
        f"**Head:** `{head['source']}`"
        f" updated `{head.get('updated_at') or 'unknown'}`"
        f" (registry revision `{head.get('registry_revision') or 'unknown'}`).",
        "",
        *_render_coverage(head),
        *_render_drift(report),
        "",
        "## Scope",
        "",
        "This audit reports only platform-proof coverage. It does not sign, "
        "publish, or mutate the registry, and it does not replace the "
        "production signing gate.",
        "",
    ]
    return "\n".join(lines)
