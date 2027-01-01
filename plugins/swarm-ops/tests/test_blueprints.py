"""Blueprint discovery, DAG validation, variables and the factory."""

from __future__ import annotations

import json
from pathlib import Path

from hermes_sdk import ToolError

from conftest import FIXTURES, T0, create_swarm, scripted_llm

BUILTINS = {"code-review", "content-launch", "incident-response", "market-briefing", "research-sprint"}
ROLE_KINDS = {"planner", "researcher", "worker", "verifier", "critic", "scribe"}


def _error(result) -> ToolError:
    assert isinstance(result, ToolError), result
    return result


def test_builtin_blueprints_listed(host):
    result = host.call_tool("swarm_blueprints", {})
    assert result["count"] == 5
    assert {bp["id"] for bp in result["blueprints"]} == BUILTINS
    assert result["errors"] == []
    for bp in result["blueprints"]:
        assert bp["source"] == "builtin"
        assert 4 <= bp["task_count"] <= 6
        assert bp["roles"] and bp["description"]
        assert bp["budget"]["max_llm_calls"] >= 1
        assert bp["budget"]["max_attempts"] == 3
        assert isinstance(bp["vars"], list)


def test_blueprint_detail_shows_tasks_and_order(host):
    detail = host.call_tool("swarm_blueprints", {"blueprint": "research-sprint"})["blueprint"]
    assert detail["id"] == "research-sprint"
    assert detail["task_count"] == 5
    task_ids = [task["id"] for task in detail["tasks"]]
    assert task_ids == ["frame", "gather", "synthesize", "draft", "review"]
    assert detail["priority_order"] == task_ids
    assert detail["tasks"][0]["acceptance"] == ["contains: questions"]
    assert detail["tasks"][1]["depends_on"] == ["frame"]
    assert detail["budget"] == {"max_llm_calls": 16, "max_minutes": 180, "max_attempts": 3}
    assert {role["name"] for role in detail["roles"]} == {"lead", "scout", "analyst", "reviewer", "scribe"}


def test_builtin_blueprints_are_valid_dags(host):
    listed = host.call_tool("swarm_blueprints", {})["blueprints"]
    for summary in listed:
        detail = host.call_tool("swarm_blueprints", {"blueprint": summary["id"]})["blueprint"]
        order = detail["priority_order"]
        assert sorted(order) == sorted(task["id"] for task in detail["tasks"])
        roles = {role["name"] for role in detail["roles"]}
        for task in detail["tasks"]:
            assert task["role"] in roles
            for dep in task["depends_on"]:
                assert order.index(dep) < order.index(task["id"])
            for criterion in task["acceptance"]:
                assert criterion.startswith(("contains:", "requires-evidence", "min-evidence:"))
        kinds = {role["kind"] for role in detail["roles"]}
        assert kinds <= ROLE_KINDS and len(kinds) >= 3


def test_create_substitutes_blueprint_vars(host):
    created = host.call_tool("swarm_create", {
        "blueprint": "research-sprint", "now": T0,
        "vars": {"topic": "compost pickup", "audience": "city council"},
    })
    assert created["blueprint"] == "research-sprint"
    assert created["vars"] == {"topic": "compost pickup", "audience": "city council"}
    by_id = {task["task_id"]: task for task in created["tasks"]}
    assert "compost pickup" in by_id["frame"]["description"]
    assert "{{" not in json.dumps(created["tasks"])
    status = host.call_tool("swarm_status", {"swarm_id": created["swarm_id"], "now": T0})
    assert status["state"] == "active"
    assert status["counts"]["ready"] == 1 and status["counts"]["pending"] == 4


def test_create_missing_var_is_validation_error(host, tmp_path):
    path = tmp_path / "needs-var.yaml"
    path.write_text(
        "id: needs-var\ntitle: Needs Var\nroles:\n  - name: lead\n    kind: planner\n"
        "tasks:\n  - id: only\n    title: Only\n    description: Write about {{subject}}.\n"
        "    role: lead\n    depends_on: []\n",
        encoding="utf-8",
    )
    error = _error(host.call_tool("swarm_create", {"blueprint": str(path), "now": T0}))
    assert error.details["reason"] == "validation_error"
    assert "subject" in error.message


def test_create_from_policy_checked_path_and_read_denied(make_host_fixture):
    path = FIXTURES / "custom-swarm.yaml"
    allowed = make_host_fixture()
    allowed.__enter__()
    created = allowed.call_tool("swarm_create", {"blueprint": str(path), "now": T0})
    assert created["blueprint_source"] == "path"
    assert created["vars"] == {"product": "widget", "queue": "tier-one"}
    assert [task["task_id"] for task in created["tasks"]] == ["triage", "reply", "review"]

    from hermes_sdk.testing import FakePolicy

    denied_host = make_host_fixture(policy=FakePolicy(denied_reads={str(path.resolve())}))
    denied_host.__enter__()
    error = _error(denied_host.call_tool("swarm_create", {"blueprint": str(path), "now": T0}))
    assert error.details["reason"] == "read_denied"
    assert "read policy" in error.message


def test_create_unknown_blueprint_is_not_found(host):
    error = _error(host.call_tool("swarm_create", {"blueprint": "no-such-blueprint", "now": T0}))
    assert error.details["reason"] == "not_found"
    assert "research-sprint" in error.message


def test_dag_cycle_refused_with_cycle_reason(host):
    error = _error(host.call_tool("swarm_create", {"blueprint": str(FIXTURES / "cycle-swarm.yaml"), "now": T0}))
    assert error.details["reason"] == "cycle"
    assert "alpha -> " in error.message
    assert error.message.count("->") >= 3


def test_dag_unknown_dependency_refused(host):
    error = _error(host.call_tool("swarm_create", {"blueprint": str(FIXTURES / "unknown-dep.yaml"), "now": T0}))
    assert error.details["reason"] == "validation_error"
    assert "unknown task 'missing'" in error.message


def test_dag_duplicate_task_ids_refused(host):
    error = _error(host.call_tool("swarm_create", {"blueprint": str(FIXTURES / "duplicate-tasks.yaml"), "now": T0}))
    assert error.details["reason"] == "validation_error"
    assert "duplicate task id 'once'" in error.message


def test_dag_unknown_role_and_bad_kind_refused(host, tmp_path):
    error = _error(host.call_tool("swarm_create", {"blueprint": str(FIXTURES / "unknown-role.yaml"), "now": T0}))
    assert error.details["reason"] == "validation_error"
    assert "unknown role 'wizard'" in error.message

    bad_kind = tmp_path / "bad-kind.yaml"
    bad_kind.write_text(
        "id: bad-kind\ntitle: Bad Kind\nroles:\n  - name: lead\n    kind: boss\n"
        "tasks:\n  - id: only\n    title: Only\n    role: lead\n    depends_on: []\n",
        encoding="utf-8",
    )
    error = _error(host.call_tool("swarm_create", {"blueprint": str(bad_kind), "now": T0}))
    assert error.details["reason"] == "validation_error"
    assert "unknown kind 'boss'" in error.message


def test_budget_overrides_defaults_and_validation(host):
    created = host.call_tool("swarm_create", {
        "blueprint": "code-review", "now": T0,
        "overrides": {"budget": {"max_llm_calls": 3, "max_minutes": 30, "max_attempts": 2}},
    })
    assert created["budget"] == {"max_llm_calls": 3, "max_minutes": 30, "max_attempts": 2}
    assert all(task["max_attempts"] == 2 for task in created["tasks"])
    blueprint_default = host.call_tool("swarm_create", {"blueprint": "code-review", "now": T0})
    assert blueprint_default["budget"]["max_llm_calls"] == 12
    error = _error(host.call_tool("swarm_create", {
        "blueprint": "code-review", "now": T0, "overrides": {"budget": {"max_tokens": 5}},
    }))
    assert error.details["reason"] == "validation_error" and "max_tokens" in error.message
    error = _error(host.call_tool("swarm_create", {
        "blueprint": "code-review", "now": T0, "overrides": {"budget": {"max_llm_calls": -1}},
    }))
    assert error.details["reason"] == "validation_error"


def test_draft_swarm_is_not_claimable_until_resumed(host):
    created = host.call_tool("swarm_create", {"blueprint": "code-review", "now": T0, "draft": True})
    sid = created["swarm_id"]
    assert created["state"] == "draft" and created["ready"] == []
    first = created["tasks"][0]["task_id"]
    error = _error(host.call_tool("swarm_claim", {"task_id": first, "agent": "lead", "now": T0}))
    assert error.details["reason"] == "invalid_state"
    resumed = host.call_tool("swarm_control", {"swarm_id": sid, "action": "resume", "now": T0})
    assert resumed["state"] == "active" and resumed["unblocked"] == [first]


def test_user_blueprint_listed_and_reserved_id_flagged(host):
    data_dir = Path(host.services.data_dir)
    (data_dir / "blueprints").mkdir(parents=True, exist_ok=True)
    (data_dir / "blueprints" / "team-check.yaml").write_text(
        "id: team-check\ntitle: Team Check\nroles:\n  - name: lead\n    kind: planner\n"
        "tasks:\n  - id: start\n    title: Start\n    role: lead\n    depends_on: []\n",
        encoding="utf-8",
    )
    (data_dir / "blueprints" / "research-sprint.yaml").write_text(
        "id: research-sprint\ntitle: Shadowed\nroles:\n  - name: lead\n    kind: planner\n"
        "tasks:\n  - id: start\n    title: Start\n    role: lead\n    depends_on: []\n",
        encoding="utf-8",
    )
    (data_dir / "blueprints" / "broken.yaml").write_text("id: broken\nroles: []\ntasks: []\n", encoding="utf-8")

    listing = host.call_tool("swarm_blueprints", {})
    ids = {bp["id"] for bp in listing["blueprints"]}
    assert "team-check" in ids and "broken" not in ids
    user = next(bp for bp in listing["blueprints"] if bp["id"] == "team-check")
    assert user["source"] == "user" and user["task_count"] == 1
    errors = " | ".join(entry["error"] for entry in listing["errors"])
    assert "reserved by a built-in blueprint" in errors
    assert "roles" in errors  # broken.yaml: empty roles
    detail = host.call_tool("swarm_blueprints", {"blueprint": "research-sprint"})["blueprint"]
    assert detail["title"] == "Research Sprint" and detail["source"] == "builtin"
    assert host.call_tool("swarm_create", {"blueprint": "team-check", "now": T0})["blueprint"] == "team-check"


def test_factory_deterministic_scaffold_is_listed_and_creatable(host, tmp_path):
    result = host.call_tool("swarm_factory", {"spec": "Compare three vendors for the office lease", "now": T0})
    assert result["source"] == "deterministic"
    assert result["id"] == "compare-three-vendors-office"
    path = Path(result["path"])
    assert path.is_file() and path.parent == Path(host.services.data_dir) / "blueprints"
    assert result["task_count"] == 5
    assert [role["name"] for role in result["roles"]] == ["planner", "researcher", "worker", "verifier"]
    assert result["tasks"] == ["plan", "research", "build", "verify", "report"]
    assert "id:" in result["preview"] and "tasks:" in result["preview"]

    listing = host.call_tool("swarm_blueprints", {})
    assert any(bp["id"] == result["id"] and bp["source"] == "user" for bp in listing["blueprints"])
    created = host.call_tool("swarm_create", {"blueprint": result["id"], "now": T0})
    assert created["blueprint"] == result["id"] and created["ready"] == ["plan"]

    keyword = host.call_tool("swarm_factory", {"spec": "Launch a spring campaign for the bakery", "now": T0})
    assert keyword["task_count"] == 6 and "assets" in keyword["tasks"]


def test_factory_never_overwrites(host):
    spec = "Audit the warehouse security posture"
    first = host.call_tool("swarm_factory", {"spec": spec, "now": T0})
    assert first["source"] == "deterministic" and first["task_count"] == 6
    error = _error(host.call_tool("swarm_factory", {"spec": spec, "now": T0}))
    assert error.details["reason"] == "already_exists"
    error = _error(host.call_tool("swarm_factory", {"spec": "Research sprint", "now": T0}))
    assert error.details["reason"] == "already_exists" and "built-in" in error.message
    blank = _error(host.call_tool("swarm_factory", {"spec": "   ", "now": T0}))
    assert blank.details["reason"] == "validation_error"


def test_factory_uses_valid_llm_draft_and_falls_back(make_host_fixture):
    draft = {
        "title": "Vendor Check", "description": "Check vendors before renewal.",
        "roles": [{"name": "lead", "kind": "planner"}, {"name": "checker", "kind": "verifier"}],
        "tasks": [
            {"id": "collect", "title": "Collect documents", "description": "Collect the vendor docs.",
             "role": "checker", "depends_on": [], "acceptance": ["requires-evidence"], "priority": "high"},
            {"id": "decide", "title": "Decide", "description": "Make the call.", "role": "lead",
             "depends_on": ["collect"], "acceptance": [], "priority": "medium"},
        ],
    }
    llm = scripted_llm(draft, {"title": "Broken", "roles": [], "tasks": []})
    host = make_host_fixture(llm=llm)
    host.__enter__()
    result = host.call_tool("swarm_factory", {"spec": "Check vendors before renewal", "now": T0})
    assert result["source"] == "llm" and result["tasks"] == ["collect", "decide"]
    assert result["title"] == "Vendor Check"
    assert llm.calls[0]["purpose"] == "swarm_ops_factory"
    assert llm.calls[0]["schema"]["required"] == ["title", "description", "roles", "tasks"]

    fallback = host.call_tool("swarm_factory", {"spec": "Plan the summer fundraiser", "now": T0})
    assert fallback["source"] == "deterministic" and fallback["task_count"] == 5

    no_llm = make_host_fixture(llm=scripted_llm())
    no_llm.__enter__()
    skipped = no_llm.call_tool("swarm_factory", {"spec": "Plan the winter fundraiser", "use_llm": False, "now": T0})
    assert skipped["source"] == "deterministic"


def test_factory_output_round_trips_through_yaml(host):
    from conftest import submodule

    blueprints = submodule("blueprints")
    result = host.call_tool("swarm_factory", {"spec": "Draft the annual report", "now": T0})
    text = Path(result["path"]).read_text(encoding="utf-8")
    parsed = blueprints.parse_yaml(text)
    assert parsed["id"] == "draft-annual-report"
    assert [task["id"] for task in parsed["tasks"]] == result["tasks"]
    redumped = blueprints.dump_yaml(parsed)
    assert blueprints.parse_yaml(redumped) == parsed
