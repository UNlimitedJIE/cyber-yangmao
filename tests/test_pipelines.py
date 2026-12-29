"""Validate all MaaFramework 6.x JSON pipelines directly with `maa.resource.Resource`."""

from pathlib import Path

from maa.resource import Resource

from cyber_yangmao.config import load_config


def test_all_pipelines_load_in_maaframework() -> None:
    cfg = load_config()
    pipeline_dir = cfg.pipeline_dir
    files = sorted(pipeline_dir.glob("*.json"))
    assert len(files) >= 5

    resource = Resource()
    job = resource.post_pipeline(pipeline_dir).wait()
    assert job.succeeded, f"MaaFramework failed to load pipeline directory: {pipeline_dir}"

    # Verify every configured Android flow entry exists and guards are wired
    for name, flow in cfg.android.flows.items():
        node = resource.get_node_data(flow.entry)
        assert node is not None, f"Flow '{name}' entry '{flow.entry}' missing from pipelines"
        next_names = [n["name"] for n in node["next"]]
        assert next_names[0] == "GuardFailClosed", (
            f"Flow '{name}' entry '{flow.entry}' must put GuardFailClosed first in next"
        )
        assert "GuardCaptchaPause" in next_names, (
            f"Flow '{name}' entry '{flow.entry}' must include GuardCaptchaPause in next"
        )


def test_common_guard_nodes_exist() -> None:
    cfg = load_config()
    resource = Resource()
    job = resource.post_pipeline(cfg.pipeline_dir / "common_guard.json").wait()
    assert job.succeeded

    for required in ("GuardFailClosed", "GuardCaptchaPause", "CommonDismissPopup", "CommonHumanDelay"):
        assert resource.get_node_data(required) is not None, f"Missing guard node: {required}"
