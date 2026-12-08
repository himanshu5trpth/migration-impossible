"""Reporters for Migration Impossible (`migratecheck`): terminal, JSON, Markdown, and offline HTML Dossier."""

from __future__ import annotations

import html
import json
from pathlib import Path

from .models import (
    ALIAS,
    MigrateReport,
    PROJECT_NAME,
    STATUS_FAIL,
    STATUS_NOT_RUN,
    STATUS_PASS,
    STATUS_UNKNOWN,
    STATUS_WARNING,
    VERSION,
)


def render_terminal(
    report: MigrateReport,
    *,
    verbose: bool = False,
    quiet: bool = False,
) -> str:
    """Render spy-briefing terminal report with fail-closed verdicts and caveats."""
    if quiet:
        fails = sum(1 for h in report.hazards if h.severity == STATUS_FAIL)
        warns = sum(1 for h in report.hazards if h.severity == STATUS_WARNING)
        return (
            f"{ALIAS}: {Path(report.migrations_source).name} | "
            f"{report.overall_status} | Safety {report.risk_score}/100 | "
            f"{fails} FAIL hazards, {warns} WARN | "
            f"Rehearsal={report.rehearsal.status} | Rollback={report.rollback.overall_classification}\n"
        )

    lines: list[str] = [
        f"{PROJECT_NAME} ({ALIAS} v{VERSION}) — Trench-Coat DDL Briefing",
        f"Target      : {report.migrations_source} ({len(report.migration_files)} file(s))",
        f"Sandbox     : {report.target_decision.engine} -> {report.target_decision.target_dsn} "
        f"[{'DISPOSABLE OK' if report.target_decision.allowed else 'BLOCKED'}]",
        f"Mission     : [{report.overall_status}] {report.mission_verdict} (Safety Score: {report.risk_score}/100)",
        f'Agent Note  : "{report.briefing_quip}"',
        "",
        "--- Lock & Data-Loss Laser Grid ---",
    ]

    if not report.hazards:
        lines.append("[PASS   ] No blocking DDL lock hazards or destructive drops tripped the grid.")
    else:
        for h in report.hazards:
            lines.append(
                f"[{h.severity:<7}] {h.rule_id} ({h.lock_level}) in {h.migration_file}#{h.statement_index}: {h.title}"
            )
            if verbose or h.severity in (STATUS_FAIL, STATUS_WARNING):
                lines.append(f"          SQL : {h.sql_snippet}")
                lines.append(f"          Risk: {h.explanation}")
                lines.append(f"          Fix : {h.remediation}")

    lines.extend(["", "--- Disposable Sandbox Rehearsal ---"])
    reh = report.rehearsal
    lines.append(
        f"[{reh.status:<7}] Engine={reh.engine} | DryRun={reh.dry_run} | "
        f"Executed={len(reh.executed_files)} file(s) | {reh.duration_ms:.1f} ms"
    )
    if reh.error_message:
        lines.append(f"          Breaker : {reh.failed_file or 'target'} -> {reh.error_message}")
    if reh.failed_statement and verbose:
        lines.append(f"          Failed  : {reh.failed_statement}")

    for inv in reh.invariants:
        if verbose or inv.status != STATUS_PASS:
            lines.append(
                f"[{inv.status:<7}] Invariant {inv.name}: expected {inv.expected}, got {inv.actual}"
            )
            if inv.details and (verbose or inv.status != STATUS_PASS):
                lines.append(f"          Details : {inv.details}")

    if verbose and (reh.schema_diff.columns_added or reh.schema_diff.columns_removed or reh.schema_diff.row_counts_after):
        lines.append(
            f"          Diff    : +cols={reh.schema_diff.columns_added or 'none'} | "
            f"-cols={reh.schema_diff.columns_removed or 'none'} | "
            f"rows_after={reh.schema_diff.row_counts_after}"
        )

    lines.extend(["", "--- Rollback & Irreversibility Assessment ---"])
    lines.append(
        f"[{report.rollback.status:<7}] Overall Classification: {report.rollback.overall_classification}"
    )
    for st in report.rollback.steps:
        if verbose or st.classification != "SAFE_REVERSIBLE":
            lines.append(f"          {st.migration_file}: {st.classification} ({st.down_sql_status})")
            lines.append(f"          Reason : {st.reason}")

    if verbose and report.rollback.expand_contract_checklist:
        lines.extend(["", "--- Expand-and-Contract Field Checklist ---"])
        for item in report.rollback.expand_contract_checklist:
            lines.append(f"  {item}")

    lines.extend(["", "--- Field Caveats ---"])
    for cav in report.caveats:
        lines.append(f"  * {cav}")

    return "\n".join(lines) + "\n"


def render_json(report: MigrateReport) -> str:
    """Render machine-readable JSON dossier."""
    return json.dumps(report.to_dict(), indent=2) + "\n"


def render_markdown(report: MigrateReport) -> str:
    """Render Markdown DDL Rehearsal Dossier for PR reviews or runbooks."""
    lines = [
        f"# {PROJECT_NAME} (`{ALIAS}`) DDL Rehearsal Dossier",
        "",
        f"- **Target**: `{report.migrations_source}` ({len(report.migration_files)} file(s))",
        f"- **Sandbox Target**: `{report.target_decision.engine}` (`{report.target_decision.target_dsn}`)",
        f"- **Mission Status**: **{report.overall_status}** — {report.mission_verdict} (Safety Score: **{report.risk_score}/100**)",
        f"- **Rollback Classification**: `{report.rollback.overall_classification}`",
        f"- **Agent Note**: *{report.briefing_quip}*",
        "",
        "## Lock & Data-Loss Hazards",
        "",
    ]
    if not report.hazards:
        lines.append("No blocking DDL lock hazards detected.")
    else:
        lines.extend(
            [
                "| Severity | Rule | Lock | File | Finding | Remediation |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for h in report.hazards:
            title_esc = h.title.replace("|", "\\|")
            rem_esc = h.remediation.replace("|", "\\|")
            lines.append(
                f"| **{h.severity}** | `{h.rule_id}` | `{h.lock_level}` | `{h.migration_file}` | "
                f"{title_esc} | {rem_esc} |"
            )

    lines.extend(["", "## Rehearsal & Invariants", ""])
    lines.append(
        f"- **Rehearsal Status**: **{report.rehearsal.status}** (`{report.rehearsal.engine}`, dry_run=`{report.rehearsal.dry_run}`)"
    )
    if report.rehearsal.error_message:
        lines.append(f"- **Execution Error**: `{report.rehearsal.error_message}`")
    if report.rehearsal.invariants:
        lines.extend(
            [
                "",
                "| Invariant | Table | Status | Expected | Actual |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for inv in report.rehearsal.invariants:
            lines.append(
                f"| `{inv.name}` | `{inv.table}` | **{inv.status}** | `{inv.expected}` | `{inv.actual}` |"
            )

    lines.extend(["", "## Expand-and-Contract Checklist", ""])
    for item in report.rollback.expand_contract_checklist:
        lines.append(f"- {item}")

    lines.extend(["", "## Caveats", ""])
    for c in report.caveats:
        lines.append(f"- {c}")

    return "\n".join(lines) + "\n"


def render_html_dossier(report: MigrateReport) -> str:
    """Render single-file offline dark-mode HTML DDL Rehearsal Dossier."""
    score_col = "#67C6AC" if report.risk_score >= 85 else ("#F3A66A" if report.risk_score >= 55 else "#EF4444")
    fails = sum(1 for h in report.hazards if h.severity == STATUS_FAIL)
    warns = sum(1 for h in report.hazards if h.severity == STATUS_WARNING)

    hazard_cards: list[str] = []
    if not report.hazards:
        hazard_cards.append(
            '<div class="card pass" data-sev="PASS">'
            '<div class="c-head"><span class="pill pass">PASS</span> <strong>Laser Grid Clear</strong></div>'
            '<p>Zero lock-heavy or destructive DDL statements detected in the forward SQL.</p></div>'
        )
    else:
        for h in report.hazards:
            cls = h.severity.lower()
            hazard_cards.append(
                f'<div class="card {cls}" data-sev="{html.escape(h.severity)}">'
                f'<div class="c-head">'
                f'<span class="pill {cls}">{html.escape(h.severity)}</span>'
                f'<span class="rid">{html.escape(h.rule_id)}</span>'
                f'<span class="lock">{html.escape(h.lock_level)}</span>'
                f'<strong>{html.escape(h.title)}</strong>'
                f'<span class="loc">{html.escape(h.migration_file)}#{h.statement_index}</span>'
                f"</div>"
                f'<pre class="sql">{html.escape(h.sql_snippet)}</pre>'
                f'<p class="exp">{html.escape(h.explanation)}</p>'
                f'<p class="fix"><strong>Defusal:</strong> {html.escape(h.remediation)}</p>'
                f"</div>"
            )

    inv_rows: list[str] = []
    for inv in report.rehearsal.invariants:
        icls = inv.status.lower().replace("_", "-")
        inv_rows.append(
            f"<tr>"
            f"<td><code>{html.escape(inv.name)}</code></td>"
            f"<td><code>{html.escape(inv.table)}</code></td>"
            f'<td><span class="pill {icls}">{html.escape(inv.status)}</span></td>'
            f"<td>{html.escape(inv.expected)}</td>"
            f"<td>{html.escape(inv.actual)}</td>"
            f"<td>{html.escape(inv.details)}</td>"
            f"</tr>"
        )
    if not inv_rows:
        inv_rows.append(
            '<tr><td colspan="6" class="muted">No external invariants.json evaluated for this run.</td></tr>'
        )

    diff = report.rehearsal.schema_diff
    row_compare: list[str] = []
    all_tables = sorted(set(diff.row_counts_before) | set(diff.row_counts_after))
    for t in all_tables:
        b_cnt = diff.row_counts_before.get(t, 0)
        a_cnt = diff.row_counts_after.get(t, 0)
        row_compare.append(f"<tr><td><code>{html.escape(t)}</code></td><td>{b_cnt}</td><td>{a_cnt}</td></tr>")
    if not row_compare:
        row_compare.append('<tr><td colspan="3" class="muted">No table snapshots recorded (static or dry-run).</td></tr>')

    rollback_rows: list[str] = []
    for st in report.rollback.steps:
        rcls = "fail" if "IRREVERSIBLE" in st.classification else ("warning" if "EXPAND" in st.classification else "pass")
        rollback_rows.append(
            f'<div class="rb-item">'
            f'<div><span class="pill {rcls}">{html.escape(st.classification)}</span> '
            f'<strong>{html.escape(st.migration_file)}</strong> '
            f'<span class="muted">({html.escape(st.down_sql_status)})</span></div>'
            f'<p>{html.escape(st.reason)}</p>'
            f"</div>"
        )

    checklist_li = "".join(f"<li>{html.escape(c.lstrip('[ ] '))}</li>" for c in report.rollback.expand_contract_checklist)
    caveat_li = "".join(f"<li>{html.escape(c)}</li>" for c in report.caveats)

    rehearsal_err = (
        f'<div class="err-box"><strong>Sandbox Breaker ({html.escape(report.rehearsal.failed_file or "rehearsal")}):</strong> '
        f'<code>{html.escape(report.rehearsal.error_message)}</code></div>'
        if report.rehearsal.error_message
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{PROJECT_NAME} — DDL Rehearsal Dossier</title>
<style>
  :root {{
    --bg: #0b1120; --panel: #131c31; --border: #263247;
    --ink: #e2e8f0; --muted: #94a3b8;
    --purple: #9f91d9; --coral: #f3a66a; --mint: #67c6ac; --red: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--ink); line-height: 1.5; }}
  .wrap {{ max-width: 1120px; margin: 0 auto; padding: 28px 20px 60px; }}
  .hero {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 18px; background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 22px 26px; margin-bottom: 22px; }}
  .brand {{ font-size: 13px; text-transform: uppercase; letter-spacing: 0.1em; color: var(--purple); font-weight: 700; }}
  h1 {{ margin: 4px 0 6px; font-size: 26px; }}
  .quip {{ color: var(--muted); font-style: italic; margin: 0; }}
  .score-box {{ text-align: right; min-width: 180px; }}
  .score {{ font-size: 38px; font-weight: 800; color: {score_col}; line-height: 1.1; }}
  .meta-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-bottom: 24px; }}
  .meta-tile {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }}
  .meta-tile .lbl {{ font-size: 12px; color: var(--muted); text-transform: uppercase; }}
  .meta-tile .val {{ font-size: 15px; font-weight: 600; margin-top: 4px; word-break: break-word; }}
  h2 {{ font-size: 18px; margin: 26px 0 12px; color: var(--purple); border-bottom: 1px solid var(--border); padding-bottom: 6px; }}
  .filters {{ display: flex; gap: 8px; margin-bottom: 14px; flex-wrap: wrap; }}
  .fbtn {{ background: var(--panel); color: var(--ink); border: 1px solid var(--border); border-radius: 999px; padding: 6px 14px; cursor: pointer; font-size: 13px; }}
  .fbtn.active {{ border-color: var(--purple); background: rgba(159, 145, 217, 0.16); }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-left: 4px solid var(--purple); border-radius: 10px; padding: 14px 16px; margin-bottom: 12px; }}
  .card.fail {{ border-left-color: var(--red); }}
  .card.warning {{ border-left-color: var(--coral); }}
  .card.pass {{ border-left-color: var(--mint); }}
  .c-head {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px; }}
  .pill {{ display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; letter-spacing: 0.04em; }}
  .pill.fail {{ background: rgba(239, 68, 68, 0.2); color: #fca5a5; }}
  .pill.warning {{ background: rgba(243, 166, 106, 0.2); color: var(--coral); }}
  .pill.pass {{ background: rgba(103, 198, 172, 0.2); color: var(--mint); }}
  .pill.not-run, .pill.unknown {{ background: rgba(148, 163, 184, 0.2); color: #cbd5e1; }}
  .rid {{ font-family: monospace; color: var(--purple); font-weight: 700; }}
  .lock {{ font-family: monospace; font-size: 12px; background: #0b1120; padding: 2px 7px; border-radius: 5px; color: var(--coral); }}
  .loc {{ margin-left: auto; font-family: monospace; font-size: 12px; color: var(--muted); }}
  pre.sql {{ background: #070b14; border: 1px solid var(--border); padding: 10px 12px; border-radius: 8px; overflow-x: auto; font-size: 13px; color: #f8fafc; }}
  .exp {{ margin: 8px 0 4px; font-size: 14px; }}
  .fix {{ margin: 0; font-size: 14px; color: var(--mint); }}
  .err-box {{ background: rgba(239, 68, 68, 0.14); border: 1px solid var(--red); padding: 12px 14px; border-radius: 10px; margin-bottom: 14px; }}
  table {{ width: 100%; border-collapse: collapse; background: var(--panel); border-radius: 10px; overflow: hidden; margin-bottom: 16px; }}
  th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); font-size: 13px; }}
  th {{ background: #18233c; color: var(--purple); font-weight: 700; }}
  .rb-item {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 12px 16px; margin-bottom: 10px; }}
  .checklist, .caveats {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px 22px; }}
  .caveats {{ border-color: rgba(243, 166, 106, 0.5); color: #fed7aa; }}
  .muted {{ color: var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <div>
      <div class="brand">{PROJECT_NAME} ({ALIAS} v{VERSION}) // DDL Rehearsal Dossier</div>
      <h1>{html.escape(report.mission_verdict)}</h1>
      <p class="quip">"{html.escape(report.briefing_quip)}"</p>
    </div>
    <div class="score-box">
      <div class="score">{report.risk_score}/100</div>
      <div><span class="pill {report.overall_status.lower().replace('_', '-')}">{html.escape(report.overall_status)}</span></div>
    </div>
  </div>

  <div class="meta-grid">
    <div class="meta-tile"><div class="lbl">Target Migrations</div><div class="val">{html.escape(report.migrations_source)}</div></div>
    <div class="meta-tile"><div class="lbl">Sandbox Guard</div><div class="val">{html.escape(report.target_decision.engine)} ({'DISPOSABLE' if report.target_decision.allowed else 'BLOCKED'})</div></div>
    <div class="meta-tile"><div class="lbl">Rehearsal Run</div><div class="val">{html.escape(report.rehearsal.status)} ({report.rehearsal.duration_ms:.1f} ms)</div></div>
    <div class="meta-tile"><div class="lbl">Rollback Verdict</div><div class="val">{html.escape(report.rollback.overall_classification)}</div></div>
  </div>

  <h2>Lock &amp; Data-Loss Laser Grid ({fails} FAIL, {warns} WARNING)</h2>
  <div class="filters">
    <button class="fbtn active" onclick="filterCards('ALL', this)">All ({len(report.hazards) or 1})</button>
    <button class="fbtn" onclick="filterCards('FAIL', this)">FAIL ({fails})</button>
    <button class="fbtn" onclick="filterCards('WARNING', this)">WARNING ({warns})</button>
  </div>
  <div id="hazard-list">
    {''.join(hazard_cards)}
  </div>

  <h2>Disposable Sandbox Rehearsal &amp; Row Invariants</h2>
  {rehearsal_err}
  <table>
    <thead><tr><th>Invariant</th><th>Table</th><th>Status</th><th>Expected</th><th>Actual</th><th>Details</th></tr></thead>
    <tbody>{''.join(inv_rows)}</tbody>
  </table>

  <table>
    <thead><tr><th>Table</th><th>Rows Before</th><th>Rows After</th></tr></thead>
    <tbody>{''.join(row_compare)}</tbody>
  </table>

  <h2>Rollback Irreversibility &amp; Expand-and-Contract Plan</h2>
  {''.join(rollback_rows)}
  <ul class="checklist">{checklist_li}</ul>

  <h2>Synthetic Rehearsal Caveats</h2>
  <ul class="caveats">{caveat_li}</ul>
</div>
<script>
function filterCards(sev, btn) {{
  document.querySelectorAll('.fbtn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('#hazard-list .card').forEach(el => {{
    el.style.display = (sev === 'ALL' || el.dataset.sev === sev) ? 'block' : 'none';
  }});
}}
</script>
</body>
</html>
"""
