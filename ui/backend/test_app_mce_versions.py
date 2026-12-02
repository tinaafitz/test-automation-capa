"""
Tests for MCE features, ROSA versions, AWS usage collection, and GitHub activity endpoints.
"""

import importlib
import json
import sys
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Module-level mocking
# ---------------------------------------------------------------------------

if "app_extensions" in sys.modules:
    if isinstance(sys.modules["app_extensions"], MagicMock):
        del sys.modules["app_extensions"]

sys.modules.setdefault(
    "app_extensions",
    MagicMock(
        register_health_endpoints=MagicMock(),
        register_monitoring_endpoints=MagicMock(),
    ),
)
sys.modules.setdefault("anthropic", MagicMock())

from fastapi.testclient import TestClient

with patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="", stderr="")):
    with patch("subprocess.Popen"):
        if "app" in sys.modules:
            importlib.reload(sys.modules["app"])
        import app as app_module

client = TestClient(app_module.app)


# =============================================
# _get_supported_versions_sync
# =============================================


from static_routes import (  # noqa: E402
    _get_supported_versions_sync,
    _quick_pick_cache,
    _quick_picks_sync,
)


def _stub_ocm(versions, err=None):
    """Patch the OCM client so these tests never depend on ambient credentials.

    Patching subprocess.run only exercised the rosa CLI path, and only when the
    machine happened to have no usable OCM credentials.
    """
    client = MagicMock()
    client.list_versions_cli.return_value = (versions, err)
    client.list_versions.return_value = ([], err)
    return patch("agents.ocm_client.get_ocm_client", return_value=client)


class TestSupportedVersions:
    def setup_method(self):
        _quick_pick_cache.update(at=0.0, value=None)

    def test_rosa_versions_success(self):
        with _stub_ocm(["4.21.0", "4.20.12", "4.20.11", "4.19.22"]):
            result = _get_supported_versions_sync()
        assert "4.21.0" in result["versions"]
        assert result["latest_version"] == "4.21.0"
        assert result["source"] == "rosa"

    def test_default_is_newest_not_second_newest(self):
        # Regression: default_version used to be versions[1], making the newest
        # release unreachable as a default.
        with _stub_ocm(["4.22.13", "4.22.12", "4.22.11"]):
            result = _get_supported_versions_sync("stable")
        assert result["default_version"] == "4.22.13"

    def test_stable_does_not_default_to_prerelease(self):
        with _stub_ocm(["5.0.0-rc.1", "4.22.13"]):
            result = _get_supported_versions_sync("stable")
        assert result["default_version"] == "4.22.13"

    def test_candidate_includes_5x_from_rosa(self):
        # The OCM REST search omits 5.x builds; rosa is the source of truth.
        with _stub_ocm(["5.0.3", "5.0.2", "4.22.13"]):
            result = _get_supported_versions_sync("candidate")
        assert result["versions"][0] == "5.0.3"
        assert result["default_version"] == "5.0.3"

    def test_rest_used_when_rosa_is_unavailable(self):
        client = MagicMock()
        client.list_versions_cli.return_value = ([], "rosa not installed")
        client.list_versions.return_value = (["4.22.13"], None)
        with patch("agents.ocm_client.get_ocm_client", return_value=client):
            result = _get_supported_versions_sync("stable")
        assert result["versions"] == ["4.22.13"]
        assert result["source"] == "ocm"

    def test_no_built_in_list_when_every_source_fails(self):
        with _stub_ocm([], err="connection refused"):
            result = _get_supported_versions_sync()
        assert result["versions"] == []
        assert result["source"] == "error"
        assert result["error"] == "connection refused"

    def test_client_exception_reports_error(self):
        with patch("agents.ocm_client.get_ocm_client", side_effect=Exception("boom")):
            result = _get_supported_versions_sync()
        assert result["versions"] == []
        assert result["source"] == "error"


class TestQuickPicks:
    def setup_method(self):
        _quick_pick_cache.update(at=0.0, value=None)

    def test_one_pick_per_channel_at_its_newest_version(self):
        by_channel = {
            "stable": ["5.0.1", "4.22.22"],
            "fast": ["5.0.3", "5.0.1"],
            "candidate": ["5.0.3", "5.0.2"],
            "eus": [],
            "nightly": ["5.1.0-0.nightly-2026-12-02-132601", "5.0.0-0.nightly-2026-11-28-074528"],
        }
        client = MagicMock()
        client.list_versions_cli.side_effect = lambda ch: (by_channel[ch], None)
        with patch("agents.ocm_client.get_ocm_client", return_value=client):
            picks = _quick_picks_sync()
        by_group = {p["channelGroup"]: p for p in picks}
        assert by_group["stable"]["version"] == "5.0.1"
        assert by_group["stable"]["label"] == "Stable 5.0"
        assert by_group["candidate"]["version"] == "5.0.3"
        # Nightly builds never get a quick pick.
        assert "nightly" not in by_group
        # A channel rosa reports no versions for is left out, not hardcoded.
        assert "eus" not in by_group

    def test_result_is_cached_between_calls(self):
        client = MagicMock()
        client.list_versions_cli.return_value = (["5.0.3"], None)
        with patch("agents.ocm_client.get_ocm_client", return_value=client):
            _quick_picks_sync()
            _quick_picks_sync()
        assert client.list_versions_cli.call_count == 4  # one per non-nightly channel, once


# =============================================
# _get_mce_features_sync
# =============================================


class TestMCEFeatures:
    @patch("app.subprocess.run")
    def test_mce_features_success(self, mock_run):
        mce_json = json.dumps({
            "items": [{
                "metadata": {"name": "multiclusterengine"},
                "status": {"phase": "Available", "currentVersion": "2.7.0"},
                "spec": {
                    "overrides": {
                        "components": [
                            {"name": "cluster-api", "enabled": True},
                            {"name": "cluster-api-provider-aws", "enabled": True},
                            {"name": "hypershift", "enabled": True},
                            {"name": "hive", "enabled": False},
                        ]
                    }
                }
            }]
        })
        # First call: oc get mce, subsequent calls: CRD checks
        mock_run.side_effect = [
            MagicMock(returncode=0, stdout=mce_json, stderr=""),
            MagicMock(returncode=0, stdout="", stderr=""),  # ROSANetwork CRD
            MagicMock(returncode=1, stdout="", stderr="not found"),  # ROSARoleConfig CRD
            MagicMock(returncode=1, stdout="", stderr="not found"),  # ROSARoleConfig alt
        ]
        result = app_module._get_mce_features_sync()
        assert "features" in result
        assert result["count"] == 4
        assert result["mce_info"]["version"] == "2.7.0"
        assert result["mce_info"]["available"] is True
        # Check feature names
        names = [f["name"] for f in result["features"]]
        assert "cluster-api" in names
        assert "hive" in names

    @patch("app.subprocess.run")
    def test_mce_features_command_fails(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="not connected")
        with pytest.raises(Exception):
            app_module._get_mce_features_sync()

    @patch("app.subprocess.run")
    def test_mce_features_timeout(self, mock_run):
        import subprocess
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="oc", timeout=30)
        with pytest.raises(Exception):
            app_module._get_mce_features_sync()

    @patch("app.subprocess.run")
    def test_mce_features_empty_items(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=json.dumps({"items": []}),
            stderr="",
        )
        result = app_module._get_mce_features_sync()
        assert result["features"] == []
        assert result["count"] == 0
        assert result["mce_info"] is None


# =============================================
# _collect_aws_usage_data
# =============================================


class TestCollectAWSUsageData:
    @patch("app.subprocess.run")
    def test_all_resources_success(self, mock_run):
        def side_effect(cmd, **kwargs):
            if "list-instance-profiles" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"InstanceProfiles": [{"a": 1}]}))
            if "list-stacks" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({
                    "StackSummaries": [
                        {"StackStatus": "CREATE_COMPLETE"},
                        {"StackStatus": "DELETE_COMPLETE"},
                    ]
                }))
            if "describe-nat-gateways" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({
                    "NatGateways": [{"State": "available"}, {"State": "deleted"}]
                }))
            if "list-hosted-zones" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"HostedZones": [{}, {}]}))
            if "list-roles" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"Roles": [{}, {}, {}]}))
            if "describe-vpcs" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"Vpcs": [{}]}))
            if "describe-instances" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"Reservations": [{"Instances": [{}, {}]}]}))
            if "describe-volumes" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"Volumes": [{}, {}, {}]}))
            if "describe-load-balancers" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"LoadBalancerDescriptions": [{}]}))
            if "describe-security-groups" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"SecurityGroups": [{}, {}]}))
            if "list-buckets" in cmd:
                return MagicMock(returncode=0, stdout=json.dumps({"Buckets": [{}]}))
            return MagicMock(returncode=0, stdout="{}")

        mock_run.side_effect = side_effect
        result = app_module._collect_aws_usage_data()
        assert result["instance_profiles"] == 1
        assert result["cloudformation_stacks"] == 1  # Excludes DELETE_COMPLETE
        assert result["nat_gateways"] == 1  # Only "available"
        assert result["route53_zones"] == 2
        assert result["iam_roles"] == 3
        assert result["vpcs"] == 1

    @patch("app.subprocess.run")
    def test_all_resources_fail(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="error")
        result = app_module._collect_aws_usage_data()
        assert result["instance_profiles"] == "error"
        assert result["nat_gateways"] == "error"

    @patch("app.subprocess.run")
    def test_timeout_returns_error(self, mock_run):
        import subprocess
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="aws", timeout=30)
        result = app_module._collect_aws_usage_data()
        assert result["instance_profiles"] == "error"


# =============================================
# /api/templates
# =============================================


class TestTemplatesEndpoint:
    def test_get_templates(self):
        resp = client.get("/api/templates")
        assert resp.status_code == 200
        data = resp.json()
        assert "templates" in data

    def test_templates_have_required_fields(self):
        resp = client.get("/api/templates")
        data = resp.json()
        for template in data["templates"]:
            assert "name" in template
            assert "description" in template


# =============================================
# /api/aws/usage-config
# =============================================


class TestAWSUsageConfig:
    def test_get_usage_config(self):
        resp = client.get("/api/aws/usage-config")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert "billedResources" in data
        assert "freeResources" in data

    def test_billed_resources_have_cost(self):
        resp = client.get("/api/aws/usage-config")
        data = resp.json()
        for resource in data["billedResources"]:
            assert "key" in resource
            assert "label" in resource
            assert "costPerMonth" in resource

    def test_free_resources_have_no_cost(self):
        resp = client.get("/api/aws/usage-config")
        data = resp.json()
        for resource in data["freeResources"]:
            assert "key" in resource
            assert "costPerMonth" not in resource or resource["costPerMonth"] == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
