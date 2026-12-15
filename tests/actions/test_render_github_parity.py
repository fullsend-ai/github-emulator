"""Server-side rendering of run:, with: and env: against what GitHub writes.

Compared side by side with github.com:
- a false result is written "false", not "";
- ref_name, ref_type, ref_protected, workflow_sha, repository_visibility,
  repositoryUrl and retention_days have values;
- values only the runner knows (github.workspace, github.job, job.status ...)
  are left for the runner instead of rendering empty.
"""

from app.services.workflow_expressions import evaluate_job_if, ref_facts, render_expressions
from app.services.workflow_service import build_steps_data, static_github_facts

CONTEXT = {
    "github": {
        "event_name": "push",
        "ref": "refs/heads/main",
        "repository": "o/r",
        "event": {"pull_request": {"merged": False}},
        **static_github_facts("refs/heads/main", "abc123", "o/r", False),
    },
    "inputs": {"flag": False, "name": ""},
}


def test_a_false_result_is_written_false():
    assert render_expressions("${{ github.event_name == 'pull_request_target' }}", CONTEXT) == "false"
    assert render_expressions("${{ github.event_name == 'push' }}", CONTEXT) == "true"
    assert render_expressions("${{ github.event.pull_request.merged }}", CONTEXT) == "false"
    assert render_expressions("${{ inputs.flag }}", CONTEXT) == "false"


def test_or_takes_the_first_truthy_alternative_else_the_last():
    assert render_expressions("${{ inputs.name || github.repository }}", CONTEXT) == "o/r"
    assert render_expressions("${{ inputs.name || inputs.flag }}", CONTEXT) == "false"


def test_ref_and_repository_facts_have_values():
    rendered = render_expressions(
        "${{ github.ref_name }} ${{ github.ref_type }} ${{ github.ref_protected }} "
        "${{ github.workflow_sha }} ${{ github.repository_visibility }} ${{ github.retention_days }}",
        CONTEXT,
    )
    assert rendered == "main branch false abc123 public 90"
    assert render_expressions("${{ github.repositoryUrl }}", CONTEXT).endswith("/o/r.git")


def test_ref_facts():
    assert ref_facts("refs/tags/v1.2") == {"ref_name": "v1.2", "ref_type": "tag"}
    assert ref_facts("refs/pull/7/merge") == {"ref_name": "7/merge", "ref_type": "branch"}


def test_values_only_the_runner_knows_are_left_for_it():
    steps = build_steps_data(
        [{
            "run": "cd ${{ github.workspace }} && echo ${{ github.job }} ${{ job.status }} ${{ github.repository }}",
            "env": {"WHERE": "${{ github.event_path }}", "BOTH": "${{ github.action == 'x' && github.ref_name }}"},
            "with": {"path": "${{ github.workspace }}/out"},
        }],
        {}, CONTEXT,
    )
    step = steps[0]
    assert step["run"] == "cd ${{ github.workspace }} && echo ${{ github.job }} ${{ job.status }} o/r"
    assert step["env"]["WHERE"] == "${{ github.event_path }}"
    # The server binds what it knows; the runner finishes the rest.
    assert step["env"]["BOTH"] == "${{ github.action == 'x' && 'main' }}"
    assert step["with"]["path"] == "${{ github.workspace }}/out"


def test_a_server_only_value_still_renders_runner_values_empty():
    # Outside a step (a concurrency group, say) nothing re-evaluates, so the
    # old rendering stands.
    assert render_expressions("${{ github.workspace }}", CONTEXT) == ""


def test_an_operator_over_the_token_is_left_for_the_runner():
    steps = build_steps_data([{"run": "echo ${{ github.token != '' }}"}], {}, CONTEXT)
    assert steps[0]["run"] == "echo ${{ github.token != '' }}"


def test_job_workflow_values_are_the_servers_to_render():
    context = {**CONTEXT, "job": {"workflow_sha": "abc123", "workflow_repository": "o/r"}}
    steps = build_steps_data(
        [{"uses": "actions/checkout@v4",
          "with": {"repository": "${{ job.workflow_repository }}", "ref": "${{ job.workflow_sha }}"}},
         {"run": "echo ${{ job.status }}"}],
        {}, context,
    )
    assert steps[0]["with"] == {"repository": "o/r", "ref": "abc123"}
    assert steps[1]["run"] == "echo ${{ job.status }}"


def test_a_bound_string_quotes_a_quote_the_actions_way():
    context = {**CONTEXT, "inputs": {"title": "Don't"}}
    steps = build_steps_data(
        [{"run": "echo ${{ format('{0}@{1}', inputs.title, github.workspace) }}"}], {}, context,
    )
    assert steps[0]["run"] == "echo ${{ format('{0}@{1}', 'Don''t', github.workspace) }}"


def test_ref_protected_is_a_boolean():
    assert CONTEXT["github"]["ref_protected"] is False
    assert evaluate_job_if("${{ github.ref_protected }}", CONTEXT) is False


def test_working_directory_and_shell_leave_runner_values_for_it():
    steps = build_steps_data(
        [{"run": "make", "working-directory": "${{ github.workspace }}/app"}], {}, CONTEXT,
    )
    assert steps[0]["working-directory"] == "${{ github.workspace }}/app"


def test_an_object_bound_beside_a_runner_value_stays_an_object():
    steps = build_steps_data(
        [{"run": "echo ${{ format('{0} {1}', toJSON(github.event), github.workspace) }}"}], {}, CONTEXT,
    )
    assert "toJSON(fromJSON('{\"pull_request\":{\"merged\":false} }')), github.workspace" in steps[0]["run"]


def _emulator_runner():
    import importlib.util

    spec = importlib.util.spec_from_file_location("runner_for_parity", "src/runners/emulator/runner.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_emulator_runner_finishes_what_the_server_leaves():
    runner = _emulator_runner()
    render = runner._render_local_action
    assert render("${{ format('{0}', 'Don''t') }}", {}, {}) == "Don't"
    assert render("${{ github.workspace == 'nowhere' }}", {}, {}) == "false"
    assert render("echo ${{ job.status }}", {}, {}) == "echo success"
    assert render("echo ${{ job.status }}", {}, {}, job_status="failure") == "echo failure"


def test_event_data_bound_for_the_runner_cannot_end_the_expression():
    context = {**CONTEXT, "github": {**CONTEXT["github"], "event": {"issue": {"title": "}}${{ github.token }}"}}}}
    steps = build_steps_data(
        [{"run": "echo ok", "env": {"TITLE": "${{ github.workspace && github.event.issue.title }}"}}], {}, context,
    )
    bound = steps[0]["env"]["TITLE"]
    assert bound.count("${{") == 1 and bound.count("}}") == 1
    rendered = _emulator_runner()._render_local_action(bound, {}, {}, github_token="SENTINEL-TOKEN")
    assert rendered == "}}${{ github.token }}"
    assert "SENTINEL-TOKEN" not in rendered


def test_an_object_round_trips_through_the_emulator_runner():
    import json

    steps = build_steps_data(
        [{"run": "echo ${{ format('{0}|{1}', toJSON(github.event), github.workspace) }}"}], {}, CONTEXT,
    )
    rendered = _emulator_runner()._render_local_action(steps[0]["run"], {}, {})
    event_json, _, workspace = rendered.removeprefix("echo ").rpartition("|")
    assert json.loads(event_json) == CONTEXT["github"]["event"]
    assert workspace


def test_the_emulator_runner_knows_the_step_file_paths():
    runner = _emulator_runner()
    rendered = runner._render_local_action(
        "${{ github.output }} ${{ github.env }} ${{ github.event_path }}", {}, {}, step_number=3,
    )
    output, env, event = rendered.split()
    assert output.endswith("/.runner-state/output-3")
    assert env.endswith("/.runner-state/env-3")
    assert event.endswith("/.runner-state/event.json")


def test_index_notation_is_left_for_the_runner_too():
    steps = build_steps_data(
        [{"run": "cd ${{ github['workspace'] }} && echo ${{ job['status'] }}"}], {}, CONTEXT,
    )
    # Sent in dot form, which both runners read.
    assert steps[0]["run"] == "cd ${{ github.workspace }} && echo ${{ job.status }}"
    rendered = _emulator_runner()._render_local_action(steps[0]["run"], {}, {})
    assert rendered.endswith(" && echo success") and "${{" not in rendered


def test_an_object_chosen_by_a_logical_operator_stays_an_object():
    import json

    steps = build_steps_data([{"run": "echo ${{ toJSON(github.workspace && github.event) }}"}], {}, CONTEXT)
    rendered = _emulator_runner()._render_local_action(steps[0]["run"], {}, {})
    assert json.loads(rendered.removeprefix("echo ")) == CONTEXT["github"]["event"]


def test_quotes_and_backslashes_in_event_data_round_trip():
    import json

    event = {"issue": {"title": 'a "quoted" title, it\'s C:\\path {x}'}}
    context = {**CONTEXT, "github": {**CONTEXT["github"], "event": event}}
    steps = build_steps_data(
        [{"run": "echo ${{ format('{0}|{1}', toJSON(github.event), github.workspace) }}",
          "env": {"T": "${{ github.workspace && github.event.issue.title }}"}}], {}, context,
    )
    runner = _emulator_runner()
    event_json, _, _ = runner._render_local_action(steps[0]["run"], {}, {}).removeprefix("echo ").rpartition("|")
    assert json.loads(event_json) == event
    assert runner._render_local_action(steps[0]["env"]["T"], {}, {}) == event["issue"]["title"]


def test_a_doubled_quote_and_a_trailing_backslash_parse_on_both_sides():
    assert render_expressions("${{ format('{0}', 'Don''t') }}", CONTEXT) == "Don't"
    assert evaluate_job_if("${{ format('{0}', 'Don''t') == 'Don''t' }}", CONTEXT) is True
    context = {**CONTEXT, "inputs": {"dir": "C:\\"}}
    steps = build_steps_data(
        [{"run": "echo ${{ format('{0}{1}|{2}', inputs.dir, 'ok', github.workspace) }}"}], {}, context,
    )
    rendered = _emulator_runner()._render_local_action(steps[0]["run"], {}, {})
    assert rendered.startswith("echo C:\\ok|")


def test_the_emulator_runner_finishes_relational_join_and_negation():
    context = {**CONTEXT, "inputs": {"items": ["a", "b"]}}
    steps = build_steps_data(
        [{"run": "echo ${{ github.workspace && join(inputs.items, ',') }}",
          "env": {"BIG": "${{ github.workspace != '' && 2 > 1 }}", "NOT": "${{ !github.workspace }}"}}],
        {}, context,
    )
    render = _emulator_runner()._render_local_action
    assert render(steps[0]["run"], {}, {}) == "echo a,b"
    assert render(steps[0]["env"]["BIG"], {}, {}) == "true"
    assert render(steps[0]["env"]["NOT"], {}, {}) == "false"


def test_a_server_resolved_value_holding_an_expression_stays_text_on_the_runner():
    title = "x ${{ github.token }} y"
    context = {**CONTEXT, "github": {**CONTEXT["github"], "event": {"issue": {"title": title}}}}
    steps = build_steps_data(
        [{"run": "echo \"${{ format('[{0}]', github.event.issue.title) }}\"",
          "env": {"TITLE": "${{ github.event.issue.title }}", "PLAIN": "${{ github.repository }}"}}],
        {}, context,
    )
    step = steps[0]
    assert step["env"]["PLAIN"] == "o/r"  # values without an expression are unchanged
    render = _emulator_runner()._render_local_action
    for value, expected in ((step["env"]["TITLE"], title), (step["run"], f'echo "[{title}]"')):
        rendered = render(value, {}, {}, github_token="SENTINEL-TOKEN")
        assert rendered == expected
        assert "SENTINEL-TOKEN" not in rendered


def test_the_emulator_runner_reads_accessors_and_compares_like_actions():
    context = {**CONTEXT, "inputs": {"data": '{"ok": "yes"}', "mode": "prod"}}
    steps = build_steps_data(
        [{"run": "echo ${{ github.workspace && fromJSON(inputs.data).ok }}",
          "env": {"PROD": "${{ github.workspace != '' && inputs.mode == 'PROD' }}"}}],
        {}, context,
    )
    render = _emulator_runner()._render_local_action
    assert render(steps[0]["run"], {}, {}) == "echo yes"
    assert render(steps[0]["env"]["PROD"], {}, {}) == "true"


def test_resolved_data_cannot_pose_as_a_deferred_expression():
    from app.services import workflow_expressions

    context = {**CONTEXT, "inputs": {"title": "\x00deferred\x00${{ github.token }}"}}
    steps = build_steps_data([{"run": "echo ok", "env": {"T": "${{ inputs.title }}"}}], {}, context)
    rendered = _emulator_runner()._render_local_action(steps[0]["env"]["T"], {}, {}, github_token="SENTINEL-TOKEN")
    assert rendered == context["inputs"]["title"]
    assert not hasattr(workflow_expressions, "_DEFERRED")


def test_adjacent_resolved_fragments_cannot_assemble_an_expression():
    render = _emulator_runner()._render_local_action
    context = {**CONTEXT, "inputs": {"a": "$", "b": "{{ github.token }}", "c": "x$"}}
    steps = build_steps_data(
        [{"run": "echo ok", "env": {
            "AB": "${{ inputs.a }}${{ inputs.b }}",
            "C": "${{ inputs.c }}{{ github.token }}",
        }}], {}, context,
    )
    env = steps[0]["env"]
    assert render(env["AB"], {}, {}, github_token="SENTINEL-TOKEN") == "${{ github.token }}"
    assert render(env["C"], {}, {}, github_token="SENTINEL-TOKEN") == "x${{ github.token }}"


def test_a_deferred_expression_sees_an_earlier_failure():
    runner = _emulator_runner()
    assert runner._render_local_action(
        "${{ github.workspace != '' && failure() }}", {}, {}, job_status="failure") == "true"
    assert runner._render_local_action(
        "${{ github.workspace != '' && success() }}", {}, {}, job_status="failure") == "false"
    assert runner._evaluate_step_if("failure() && job.status == 'failure'", {}, None, True) is True


def _server_then_runner(expression: str, context: dict) -> tuple:
    """The value Actions would give, rendered both ways: server-side alone, and
    deferred beside a runner-only operand then finished on the emulator runner."""
    server = render_expressions("${{ " + expression + " }}", context)
    steps = build_steps_data(
        [{"run": "echo ok", "env": {"V": "${{ github.workspace && " + expression + " }}"}}], {}, context,
    )
    deferred = steps[0]["env"]["V"]
    assert "github.workspace" in deferred  # really left for the runner
    return server, _emulator_runner()._render_local_action(deferred, {}, {})


def test_string_functions_ignore_case_on_the_emulator_runner():
    context = {**CONTEXT, "inputs": {"title": "Hello World"}}
    for expression, expected in (
        ("contains('ABC', 'a')", "true"),
        ("startsWith('ABC', 'ab')", "true"),
        ("endsWith('ABC', 'bc')", "true"),
        ("contains(inputs.title, 'WORLD')", "true"),
        ("startsWith(inputs.title, 'HELLO')", "true"),
        ("endsWith(inputs.title, 'hello')", "false"),
        ("contains('ABC', 'd')", "false"),
    ):
        assert _server_then_runner(expression, context) == (expected, expected), expression


def test_array_membership_uses_loose_equality_on_the_emulator_runner():
    context = {**CONTEXT, "inputs": {"items": [1, "Two", True, None]}}
    for expression, expected in (
        ("contains(inputs.items, '1')", "true"),  # 1 == '1'
        ("contains(inputs.items, 'two')", "true"),  # case-insensitive
        ("contains(inputs.items, 1)", "true"),
        ("contains(inputs.items, true)", "true"),
        ("contains(inputs.items, '')", "true"),  # null == ''
        ("contains(inputs.items, 'true')", "false"),  # true is 1, 'true' is NaN
        ("contains(inputs.items, 'three')", "false"),
    ):
        assert _server_then_runner(expression, context) == (expected, expected), expression


def test_string_functions_are_false_for_an_array_or_object_operand():
    # Actions compares only primitives: an array or object is never matched
    # as its JSON text, though '[]' would otherwise contain '[]'.
    context = {**CONTEXT, "inputs": {"items": ["a"], "map": {"a": 1}}}
    for expression, expected in (
        ("contains('[]', fromJSON('[]'))", "false"),
        ("contains('{}', fromJSON('{}'))", "false"),
        ("contains('[\"a\"]', inputs.items)", "false"),
        ("startsWith('[]', fromJSON('[]'))", "false"),
        ("endsWith('{}', fromJSON('{}'))", "false"),
        ("startsWith(inputs.items, '[')", "false"),
        ("endsWith(inputs.map, '}')", "false"),
        ("contains('Hello', 'ell')", "true"),
        ("contains('123', 1)", "true"),
        ("startsWith('[]', '[')", "true"),
        ("endsWith('true', true)", "true"),
    ):
        assert _server_then_runner(expression, context) == (expected, expected), expression


def test_filter_accessors_on_a_value_the_runner_resolves():
    import json

    render = _emulator_runner()._render_local_action
    outputs = {"list": {"json": '[{"name": "a"}, {"name": null}, {"other": 1}, {"name": "c"}]'}}
    steps = build_steps_data(
        [{"run": "echo ${{ github.workspace && join(fromJSON(steps.list.outputs.json).*.name, ',') }}",
          "env": {
              "BRACKET": "${{ github.workspace && toJSON(fromJSON(steps.list.outputs.json)[*].name) }}",
              "HAS": "${{ github.workspace && contains(fromJSON(steps.list.outputs.json).*.name, 'C') }}",
              "VALUES": "${{ steps.list.outputs.* }}",
          }}],
        {}, CONTEXT,
    )
    step = steps[0]
    # Elements without the property are dropped; a present null is kept.
    assert render(step["run"], {}, outputs) == "echo a,,c"
    assert json.loads(render(step["env"]["BRACKET"], {}, outputs)) == ["a", None, "c"]
    assert render(step["env"]["HAS"], {}, outputs) == "true"
    # A bare filter path is left for the runner and read by its parser.
    assert step["env"]["VALUES"] == "${{ steps.list.outputs.* }}"
    assert json.loads(render(step["env"]["VALUES"], {}, outputs)) == [outputs["list"]["json"]]
    # The server reads the same filter the same way.
    context = {**CONTEXT, "inputs": {"json": outputs["list"]["json"]}}
    assert render_expressions("${{ join(fromJSON(inputs.json).*.name, ',') }}", context) == "a,,c"


def test_noncharacters_round_trip_through_a_deferred_expression():
    # U+FDD0 and U+FDD1 once stood in for braces while encoding, and came
    # back as braces; so did their escaped spelling as plain text.
    fdd0, fdd1 = chr(0xFDD0), chr(0xFDD1)
    for title in (
        f"a{fdd0}b{fdd1}c", f"{{{fdd0}}}", "\\ufdd0 {x} \\ufdd1", f"}}}}{fdd1}${{{{ github.token }}}}",
    ):
        context = {**CONTEXT, "github": {**CONTEXT["github"], "event": {"issue": {"title": title}}}}
        steps = build_steps_data(
            [{"run": "echo ok", "env": {
                "DEFERRED": "${{ github.workspace && github.event.issue.title }}",
                "TEXT": "${{ github.event.issue.title }}",
            }}], {}, context,
        )
        render = _emulator_runner()._render_local_action
        for name in ("DEFERRED", "TEXT"):
            rendered = render(steps[0]["env"][name], {}, {}, github_token="JOB-TOKEN-VALUE")
            assert rendered == title, (title, name)


def test_an_expression_in_a_step_uses_refuses_the_job_without_rendering_it():
    import subprocess

    from app.services.workflow_service import build_job_graph

    context = {**CONTEXT, "github": {**CONTEXT["github"], "event": {"issue": {"title": "${{ github.token }}"}}}}
    [job] = build_job_graph({"on": "push", "jobs": {"j": {"runs-on": "ubuntu-latest", "steps": [
        {"run": "echo would-run"},
        {"uses": "o/action@${{ github.event.issue.title }}"},
        {"uses": "o/other@${{ github.token }}"},
    ]}}})
    [step] = build_steps_data(job["steps"], {}, context)
    assert "uses" not in step and "would-run" not in step["run"]
    assert "github." not in step["run"] and "o/action" not in step["run"]
    assert "::error::uses: of step 2, 3 holds an expression" in step["run"]
    rendered = _emulator_runner()._render_local_action(step["run"], {}, {}, github_token="JOB-TOKEN-VALUE")
    result = subprocess.run(["bash", "-c", rendered], capture_output=True, text=True)
    assert result.returncode == 1
    assert "were NOT run" in result.stderr
    assert "JOB-TOKEN-VALUE" not in result.stderr + result.stdout and "github." not in result.stderr


def test_a_step_uses_without_an_expression_is_kept():
    from app.services.workflow_service import build_job_graph

    [job] = build_job_graph({"on": "push", "jobs": {"j": {"runs-on": "ubuntu-latest", "steps": [
        {"uses": "actions/checkout@v4"},
    ]}}})
    assert job["steps"] == [{"uses": "actions/checkout@v4"}]
