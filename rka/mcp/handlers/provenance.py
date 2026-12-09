"""Decision supersession, provenance tracing and belief handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from typing import (
    Literal,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _record_entity,
    _strip_none,
    tool,
)


@tool(category="decision")
async def rka_supersede_decision(
    old_decision_id: str,
    question: str,
    chosen: str,
    rationale: str,
    decided_by: str = "brain",
    phase: str | None = None,
    kind: str = "decision",
    related_journal: list[str] | None = None,
    related_literature: list[str] | None = None,
    related_missions: list[str] | None = None,
    parent_id: str | None = None,
    options: list[dict] | None = None,
    assumptions: list[str] | None = None,
    tags: list[str] | None = None,
    status: str | None = None,
    *,
    project_id: str,
) -> str:
    """Atomically supersede a decision and trigger re-distillation of affected knowledge.

    Marks the old decision as superseded, creates a new replacement decision,
    finds all journal entries linked to the old decision, marks their claims as stale,
    and enqueues re-distillation jobs.

    Args:
        old_decision_id: ID of the decision to supersede
        question: New decision question
        chosen: New chosen option
        rationale: Why the old decision is being overturned
        decided_by: Actor making the decision (brain, executor, pi)
        phase: Research phase. v2.7.0.6 — optional; when omitted, the
            service layer inherits from the OLD decision's phase. Pass
            an explicit value to cross phases.
        kind: Decision kind (decision, research_question, design_choice, operational)
        related_journal/related_literature/related_missions/parent_id/options/
        assumptions/tags/status: forwarded to the new decision so the supersede
            path has parity with rka_add_decision (preserves provenance discipline
            instead of silently dropping these fields).
    """
    # v2.7.0.5 — the FastAPI route at /api/decisions/{old}/supersede binds the
    # JSON body to DecisionSupersedeBody (extra='forbid'). The body must be flat;
    # old_decision_id stays in URL path only. Optional fields are stripped
    # below so DecisionSupersedeBody's defaults / None handling kicks in.
    body: dict = {
        "question": question,
        "chosen": chosen,
        "rationale": rationale,
        "decided_by": decided_by,
        "kind": kind,
    }
    for key, value in (
        ("phase", phase),
        ("related_journal", related_journal),
        ("related_literature", related_literature),
        ("related_missions", related_missions),
        ("parent_id", parent_id),
        ("options", options),
        ("assumptions", assumptions),
        ("tags", tags),
        ("status", status),
    ):
        if value is not None:
            body[key] = value

    async with _client(project_id) as c:
        r = await c.post(f"/api/decisions/{old_decision_id}/supersede", json=body)
        _raise_with_detail(r)
    result = r.json()
    _record_entity(
        "decision", result.get("id", "?"), f"Supersedes {old_decision_id}: {question[:60]}"
    )
    return json.dumps(result, indent=2, default=str)


# Which stored endpoint depends on the other endpoint for provenance purposes.
# RKA's link arrows are intentionally not a single causal convention:
# ``decision --justified_by--> journal`` stores the dependent at ``source``,
# while ``decision --motivated--> mission`` stores it at ``target``.  Raw
# source/target traversal therefore reverses part of every real lifecycle.
_PROVENANCE_DEPENDENT_ENDPOINT: dict[str, Literal["source", "target"]] = {
    # The source record rests on, cites, replaces, or is scoped by the target.
    "justified_by": "source",
    "derived_from": "source",
    "cites": "source",
    "references": "source",
    "answers": "source",
    "builds_on": "source",
    "supersedes": "source",
    # The target record follows from or is supported by the source.
    "informed_by": "target",
    "motivated": "target",
    "produced": "target",
    "triggered": "target",
    "resolved_as": "target",
    "evidence_for": "target",
    "supports": "target",
    "qualifies": "target",
    "member_of": "target",
}


def _provenance_endpoint_type(
    edge: dict,
    endpoint: Literal["source", "target"],
    nodes: dict[str, dict] | None,
) -> str | None:
    """Resolve an endpoint type from the edge, ego nodes, or stable ID prefix."""
    explicit_type = edge.get(f"{endpoint}_type")
    if isinstance(explicit_type, str):
        return explicit_type

    entity_id = edge.get(endpoint)
    if not isinstance(entity_id, str):
        return None
    node = (nodes or {}).get(entity_id, {})
    node_type = node.get("type") if isinstance(node, dict) else None
    if isinstance(node_type, str):
        return node_type

    prefix_types = {
        "jrn": "journal",
        "lit": "literature",
        "dec": "decision",
    }
    return prefix_types.get(entity_id.partition("_")[0])


def _provenance_dependent_endpoint(
    edge: dict,
    nodes: dict[str, dict] | None,
) -> Literal["source", "target"] | None:
    """Return the causal dependent endpoint, including typed legacy variants."""
    relation = edge.get("link_type")
    dependent_endpoint = _PROVENANCE_DEPENDENT_ENDPOINT.get(relation)
    if relation != "informed_by":
        return dependent_endpoint

    # Canonical decision provenance is literature -> decision, so the target
    # depends on the source.  The still-supported process_paper aggregate has
    # historically stored reading-note provenance as journal -> literature
    # using the same relation name; in that typed shape the source depends on
    # the target.  Preserve both stores without guessing from arrow direction.
    source_type = _provenance_endpoint_type(edge, "source", nodes)
    target_type = _provenance_endpoint_type(edge, "target", nodes)
    if (source_type, target_type) == ("journal", "literature"):
        return "source"
    return dependent_endpoint


def _provenance_neighbor(
    edge: dict,
    current_id: str,
    *,
    direction: Literal["backward", "forward"],
    nodes: dict[str, dict] | None = None,
) -> str | None:
    """Return the next causal node for one stored edge, if traversable."""
    source = edge.get("source")
    target = edge.get("target")
    dependent_endpoint = _provenance_dependent_endpoint(edge, nodes)
    if not isinstance(source, str) or not isinstance(target, str):
        return None
    if dependent_endpoint == "source":
        dependent, dependency = source, target
    elif dependent_endpoint == "target":
        dependent, dependency = target, source
    else:
        # The database constrains current relation names.  If a future
        # migration adds one, omit it until its causal semantics are explicit
        # instead of silently guessing from physical edge orientation.
        return None
    if direction == "backward" and current_id == dependent:
        return dependency
    if direction == "forward" and current_id == dependency:
        return dependent
    return None


def _walk_provenance_edges(
    entity_id: str,
    edges: list[dict],
    *,
    direction: Literal["backward", "forward"],
    max_depth: int,
    nodes: dict[str, dict] | None = None,
) -> list[dict[str, str | int]]:
    """Directed BFS that emits every relation while expanding each node once."""
    ordered_edges = sorted(
        edges,
        key=lambda edge: (
            str(edge.get("link_type", "")),
            str(edge.get("source", "")),
            str(edge.get("target", "")),
        ),
    )
    visited = {entity_id}
    emitted_edges: set[tuple[str, str, str, str, str]] = set()
    frontier = [entity_id]
    steps: list[dict[str, str | int]] = []
    for depth in range(1, max_depth + 1):
        next_frontier: list[str] = []
        for current_id in frontier:
            for edge in ordered_edges:
                neighbor = _provenance_neighbor(
                    edge,
                    current_id,
                    direction=direction,
                    nodes=nodes,
                )
                if neighbor is None:
                    continue
                edge_key = (
                    current_id,
                    neighbor,
                    str(edge.get("link_type", "?")),
                    str(edge.get("source", "")),
                    str(edge.get("target", "")),
                )
                if edge_key in emitted_edges:
                    continue
                emitted_edges.add(edge_key)
                steps.append(
                    {
                        "entity_id": neighbor,
                        "from_id": current_id,
                        "link_type": str(edge.get("link_type", "?")),
                        "depth": depth,
                    }
                )
                # A node may be reached by parallel relations, converging
                # paths, or a cycle.  Emit every distinct edge above, but only
                # enqueue a newly discovered node so traversal stays finite.
                if neighbor not in visited:
                    visited.add(neighbor)
                    next_frontier.append(neighbor)
        if not next_frontier:
            break
        frontier = next_frontier
    return steps


def _provenance_disagreements(
    entity_ids: set[str],
    edges: list[dict],
) -> list[dict]:
    """Return unique contradiction edges touching the rendered causal story."""
    disagreements: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    for edge in sorted(
        edges,
        key=lambda item: (
            str(item.get("source", "")),
            str(item.get("target", "")),
        ),
    ):
        if edge.get("link_type") != "contradicts":
            continue
        source = edge.get("source")
        target = edge.get("target")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        if source not in entity_ids and target not in entity_ids:
            continue
        pair = tuple(sorted((source, target)))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        disagreements.append(edge)
    return disagreements


@tool(category="claims")
async def rka_trace_provenance(
    entity_id: str,
    direction: str = "both",
    max_depth: int = 3,
    *,
    project_id: str,
) -> str:
    """Trace the full reasoning chain behind any entity.

    Follows typed causal links (informed_by, justified_by, motivated, produced,
    derived_from, cites, references, supersedes) to show why something exists.
    Contradictions remain visible in a separate non-causal disagreement section.

    Args:
        entity_id: The entity ID to trace from (any type: jrn_, dec_, clm_, etc.)
        direction: backward (what led to this), forward (what this led to),
            or both. Legacy aliases upstream (backward) and downstream
            (forward) are accepted.
        max_depth: Maximum hops to traverse (default 3; endpoint range 1-3)
    """
    direction_aliases = {
        "backward": "upstream",
        "forward": "downstream",
        "upstream": "upstream",
        "downstream": "downstream",
        "both": "both",
    }
    normalized_direction = direction_aliases.get(direction)
    if normalized_direction is None:
        raise ValueError(
            "direction must be one of: backward, forward, both "
            "(legacy aliases: upstream, downstream)"
        )
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not 1 <= max_depth <= 3:
        raise ValueError("max_depth must be an integer between 1 and 3")

    async with _client(project_id) as c:
        r = await c.get(f"/api/graph/ego/{entity_id}", params={"depth": max_depth})
        _raise_with_detail(r)
    data = r.json()
    nodes = {n["id"]: n for n in data.get("nodes", [])}
    edges = data.get("edges", [])

    lines = [f"Provenance for {entity_id}:"]
    rendered_entity_ids = {entity_id}

    if normalized_direction in ("upstream", "both"):
        lines.append("\n  Upstream (what led to this):")
        upstream = _walk_provenance_edges(
            entity_id,
            edges,
            direction="backward",
            max_depth=max_depth,
            nodes=nodes,
        )
        if not upstream:
            lines.append("    (none)")
        for step in upstream:
            rendered_entity_ids.add(str(step["entity_id"]))
            node = nodes.get(step["entity_id"], {})
            indent = "    " + "  " * (step["depth"] - 1)
            lines.append(
                f"{indent}← {step['link_type']} {step['entity_id']} "
                f"[{node.get('type', '?')}] {node.get('label', '')[:80]} "
                f"(depth={step['depth']}, from={step['from_id']})"
            )

    if normalized_direction in ("downstream", "both"):
        lines.append("\n  Downstream (what this led to):")
        downstream = _walk_provenance_edges(
            entity_id,
            edges,
            direction="forward",
            max_depth=max_depth,
            nodes=nodes,
        )
        if not downstream:
            lines.append("    (none)")
        for step in downstream:
            rendered_entity_ids.add(str(step["entity_id"]))
            node = nodes.get(step["entity_id"], {})
            indent = "    " + "  " * (step["depth"] - 1)
            lines.append(
                f"{indent}→ {step['link_type']} {step['entity_id']} "
                f"[{node.get('type', '?')}] {node.get('label', '')[:80]} "
                f"(depth={step['depth']}, from={step['from_id']})"
            )

    disagreements = _provenance_disagreements(rendered_entity_ids, edges)
    if disagreements:
        lines.append("\n  Contextual disagreements (non-causal):")
        for edge in disagreements:
            source_id = edge["source"]
            target_id = edge["target"]
            source_node = nodes.get(source_id, {})
            target_node = nodes.get(target_id, {})
            lines.append(
                f"    ↔ contradicts {source_id} "
                f"[{source_node.get('type', '?')}] "
                f"{source_node.get('label', '')[:60]} ↔ {target_id} "
                f"[{target_node.get('type', '?')}] "
                f"{target_node.get('label', '')[:60]}"
            )

    return "\n".join(lines)


@tool(category="claims")
async def rka_multi_hop_retrieval(
    query: str,
    seeds: list[str] | None = None,
    max_depth: int = 3,
    max_nodes: int = 50,
    edge_weights: dict[str, float] | None = None,
    *,
    project_id: str,
) -> str:
    """Query-anchored multi-hop subgraph retrieval (v2.4).

    Seeds the traversal with the top hits from rka_search(query), then BFS-expands
    through entity_links and claim_edges with per-edge weights. Each node accumulates
    a relevance score; results are capped by max_nodes and ordered by relevance
    descending. Use this when a single rka_search isn't enough — when the answer
    depends on connected entities multiple hops from the seeds (e.g., decisions
    motivated by missions whose findings are recorded in journal entries
    contradicted by later claims).

    Per dec_01KQQPDHCKHS4YMD6QP7J7K2GW; default edge weights from
    dec_01KQQRZ0CJHB68P2F6233AHEJ5.

    Args:
        query: Natural-language query for seed selection.
        seeds: Optional explicit seed entity IDs. Bypasses search-based seeding.
        max_depth: Max BFS depth (default 3, capped at 5 by the API).
        max_nodes: Max nodes returned (default 50, capped at 500).
        edge_weights: Per-relation weights override. Defaults are
            justified_by/motivated/derived_from/evidence_for/member_of=1.0,
            contradicts=1.1, supports/qualifies=0.9,
            cites/references/informed_by=0.7, produced/resolved_as/builds_on=0.5,
            supersedes=0.3.
    """
    body: dict = {"query": query, "max_depth": max_depth, "max_nodes": max_nodes}
    if seeds is not None:
        body["seeds"] = seeds
    if edge_weights is not None:
        body["edge_weights"] = edge_weights

    async with _client(project_id) as c:
        r = await c.post("/api/graph/multi-hop", json=body)
        _raise_with_detail(r)
    data = r.json()
    nodes = data.get("nodes", [])
    edges = data.get("edges", [])
    seeds_used = data.get("seeds", [])

    lines = [
        f"## Multi-hop subgraph for: {query}",
        f"Seeds: {', '.join(seeds_used) if seeds_used else '(none — search returned nothing)'}",
        f"Returned {len(nodes)} nodes, {len(edges)} edges (max_depth={max_depth}, max_nodes={max_nodes}).",
    ]
    if not nodes:
        lines.append("\n(empty result — try a broader query or explicit seeds)")
        return "\n".join(lines)

    lines.append("\n### Ranked nodes (by relevance score):")
    for n in nodes:
        score = n.get("score", 0.0)
        depth = n.get("depth", 0)
        label = (n.get("label") or "")[:80]
        lines.append(f"  [{n.get('type', '?')}|d={depth}|s={score:.3f}] {n.get('id', '?')} {label}")

    if edges:
        lines.append(f"\n### Edges ({len(edges)} shown, weighted):")
        # Show edges sorted by weight descending so the most-load-bearing surface first
        for e in sorted(edges, key=lambda x: x.get("weight", 0.0), reverse=True)[:30]:
            w = e.get("weight", 0.0)
            lines.append(
                f"  {e.get('source', '?')} —[{e.get('link_type', '?')} w={w:.2f}]→ {e.get('target', '?')}"
            )

    return "\n".join(lines)


@tool(category="claims")
async def rka_claim_verification_pack(
    claim_ids: list[str] | None = None,
    cluster_ids: list[str] | None = None,
    research_question_ids: list[str] | None = None,
    angle_queries: list[str] | None = None,
    limit: int = 25,
    *,
    project_id: str,
) -> str:
    """Everything on record needed to check the selected claims. Read-only.

    Give at least one selector. Per claim: text and review state, the scope
    contract, reviewed evidence with observations, locators, runs and audits,
    contradicting claims, open review flags, and warnings.
    """
    body = _strip_none(
        {
            "claim_ids": claim_ids,
            "cluster_ids": cluster_ids,
            "research_question_ids": research_question_ids,
            "angle_queries": angle_queries,
            "limit": limit,
        }
    )
    async with _client(project_id) as c:
        r = await c.post("/api/graph/claim-verification-pack", json=body)
        _raise_with_detail(r)
    return json.dumps(r.json(), indent=2)


@tool(category="claims")
async def rka_collect_report_context(
    description: str,
    angle_queries: list[str] | None = None,
    max_depth: int = 2,
    max_nodes: int = 60,
    seed_limit: int = 8,
    *,
    project_id: str,
) -> str:
    """Collect the knowledge-base node set relevant to a report described in prose.

    Composite retrieval for the "I want to write a report about X" workflow:
    seeds from EVERY angle query (short 1-4 word queries you derive from the
    description — provide 3-5 of them, from different angles: components,
    bugs/fixes, decisions, evaluations), BFS-expands through entity_links +
    claim_edges with provenance-weighted edges, never lets expansion displace
    seeds, and annotates every node with `included_via` (which query + rank
    surfaced it, or which parent + link type reached it) so the bundle is
    auditable.

    ALWAYS pass angle_queries — eval-v3 measured 0.32 mean cohort recall for
    paragraph-only seeding vs 0.80 for angle-decomposed agent retrieval. After
    the call, verify borderline nodes by fetching their content, and run
    follow-up searches for report dimensions that came back thin.

    Args:
        description: The PI's prose description of the report scope.
        angle_queries: Short seed queries decomposing the description into
            search angles. The keyword-normalized description is always
            appended as one extra angle automatically.
        max_depth: BFS expansion depth (default 2, capped at 4).
        max_nodes: Result cap (default 60); seeds are exempt from the cap.
        seed_limit: Search hits taken per angle query (default 8).
    """
    body: dict = {
        "description": description,
        "max_depth": max_depth,
        "max_nodes": max_nodes,
        "seed_limit": seed_limit,
    }
    if angle_queries is not None:
        body["angle_queries"] = angle_queries

    async with _client(project_id) as c:
        r = await c.post("/api/graph/report-context", json=body)
        _raise_with_detail(r)
    data = r.json()
    nodes = data.get("nodes", [])

    lines = [
        f"## Report context for: {description[:120]}",
        f"Angle queries used: {', '.join(data.get('queries', []))}",
        f"{data.get('seed_count', 0)} seeds + {data.get('expanded_count', 0)} link-expanded nodes"
        + (" (expansion truncated by max_nodes)" if data.get("truncated") else ""),
    ]
    if not nodes:
        lines.append("\n(empty result — add angle_queries with distinctive short keywords)")
        return "\n".join(lines)

    lines.append("\n### Nodes (score-ranked; seeds first):")
    for n in nodes:
        via = n.get("included_via", {})
        if via.get("via") == "search":
            via_s = f"search:{via.get('query', '')[:30]}#{via.get('rank')}"
        else:
            via_s = f"{via.get('link_type', '?')}←{via.get('from', '?')[-8:]}"
        tags = ",".join(n.get("tags", [])[:4])
        label = (n.get("label") or "")[:70]
        lines.append(
            f"  [{n.get('type', '?')}|s={n.get('score', 0.0):.2f}|{via_s}] "
            f"{n.get('id', '?')} {label}" + (f" «{tags}»" if tags else "")
        )
    return "\n".join(lines)


@tool(category="claims")
async def rka_staleness_impact(
    entity_id: str,
    max_depth: int = 3,
    *,
    project_id: str,
) -> str:
    """Downstream blast-radius of a stale (or about-to-be-stale) entity.

    Walks DEPENDENT-direction links only (justified_by, derived_from, cites,
    answers, motivated, member_of, ...): everything whose reasoning rests on
    this entity. Use before/after superseding a decision or retracting a
    finding to see what else needs review. Raw observations (produced) are
    immutable and excluded by design.
    """
    async with _client(project_id) as c:
        r = await c.get(f"/api/graph/staleness-impact/{entity_id}", params={"max_depth": max_depth})
        _raise_with_detail(r)
    data = r.json()
    lines = [
        f"## Staleness impact of {entity_id} (status={data.get('root_status')})",
        f"{len(data.get('impacted', []))} dependent entities within depth {max_depth}:",
    ]
    for n in data.get("impacted", []):
        via = n.get("via", {})
        lines.append(
            f"  [d{n.get('depth')}|{n.get('type')}|{n.get('status')}] {n.get('id')} "
            f"via {via.get('link_type')} from {via.get('from', '')[-8:]} "
            f"{(n.get('label') or '')[:70]}"
        )
    if not data.get("impacted"):
        lines.append("  (no dependents found)")
    return "\n".join(lines)


@tool(category="missions")
async def rka_mission_guard(
    mission_id: str,
    *,
    project_id: str,
) -> str:
    """Negative knowledge relevant to a mission, for Executor pickup.

    Surfaces retracted/superseded findings and unresolved contradictions
    whose content overlaps the mission objective: approaches already
    falsified or contested that the Executor must not repeat unknowingly.
    Call this at mission pickup, alongside the mission context.
    """
    async with _client(project_id) as c:
        r = await c.get(f"/api/missions/{mission_id}/guard")
        _raise_with_detail(r)
    data = r.json()
    warnings = data.get("warnings", [])
    lines = [f"## Mission guard for {mission_id}: {len(warnings)} warnings"]
    for w in warnings:
        lines.append(
            f"  [{w.get('kind')}|rel={w.get('relevance')}] {w.get('id')}: "
            f"{w.get('excerpt', '')[:90]}"
        )
        lines.append(f"    -> {w.get('guidance')}")
    if not warnings:
        lines.append("  (no relevant negative knowledge found)")
    return "\n".join(lines)


@tool(category="claims")
async def rka_belief_as_of(
    date: str,
    *,
    project_id: str,
) -> str:
    """Reconstruct the believed-current knowledge state at a past date.

    'What did we believe in March, and what changed since?' Supersession
    transitions are exact (successor created_at); retraction transitions are
    approximated by updated_at and marked approximate.

    Args:
        date: ISO date or timestamp, e.g. "2026-03-15".
    """
    async with _client(project_id) as c:
        r = await c.get("/api/graph/as-of", params={"date": date})
        _raise_with_detail(r)
    data = r.json()
    tc = data.get("then_current", {})
    lines = [
        f"## Belief state as of {data.get('as_of')}",
        f"Then-current: {len(tc.get('decisions', []))} decisions, "
        f"{tc.get('journal_count', 0)} journal entries.",
        "### Then-current decisions:",
    ]
    for d in tc.get("decisions", [])[:30]:
        lines.append(f"  {d['id']} {d['question'][:70]} -> {d['chosen'][:50]}")
    changed = data.get("changed_since", [])
    lines.append(f"### Changed since ({len(changed)}):")
    for ch in changed[:30]:
        approx = " (approx)" if ch.get("approximate") else ""
        lines.append(
            f"  {ch['id']} [{ch.get('type')}] was: {ch.get('was', '')[:60]} "
            f"-> changed {ch.get('changed_at', '?')[:10]}{approx}"
        )
    lines.append(f"Note: {data.get('note', '')}")
    return "\n".join(lines)
