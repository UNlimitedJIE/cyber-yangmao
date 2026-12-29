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

    for required in (
        "GuardFailClosed",
        "GuardCaptchaPause",
        "CommonRetryRefresh",
        "CommonCancelCrossApp",
        "CommonRecoverBack",
        "CommonDismissPopup",
        "CommonHumanDelay",
    ):
        assert resource.get_node_data(required) is not None, f"Missing guard node: {required}"

    # Rate-limit safety: never hammer transient error refresh more than once
    retry_node = resource.get_node_data("CommonRetryRefresh")
    assert retry_node is not None and retry_node["max_hit"] == 1


def test_taobao_milestone_claim_does_not_collide_with_loan_banner() -> None:
    cfg = load_config()
    resource = Resource()
    assert resource.post_pipeline(cfg.pipeline_dir).wait().succeeded
    milestone = resource.get_node_data("TaobaoCoinClaimMilestone")
    assert milestone is not None
    reco = milestone["recognition"]
    assert reco["type"] == "Custom"
    assert reco["param"]["custom_recognition"] == "CachedOcrText"
    param = reco["param"]["custom_recognition_param"]
    # Loan banner ("借用30000淘金币") sits around y=524; milestone ROI must stay <= 500
    assert param["max_y"] <= 500
