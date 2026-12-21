"""Monitoring compiler/reconciler tests; no production API dependencies."""

import copy
import json

import pytest

import update_monitoring as m
import update_cloud_run as run


@pytest.fixture
def config():
    """Representative alert settings, independent of production configuration."""
    return {
        "project": "crea-aq-data",
        "notifications": {
            "crea-engine": "projects/crea-aq-data/notificationChannels/1",
            "legacy-webhook": "projects/crea-aq-data/notificationChannels/2",
        },
        "profiles": {
            "execution-failed": {
                "type": "execution-failed",
                "type_config": {},
                "title": "execution failed",
                "severity": "CRITICAL",
                "notify": ["crea-engine", "legacy-webhook"],
                "auto_close": "604800s",
                "evaluation_interval": "60s",
                "pending": "0s",
                "subject": "Cloud Run job ${job} failed",
                "message": "Job: ${job}\nRegion: ${region}\nExecutions: ${job_url}",
            },
            "failures-3-in-3h": {
                "type": "failure-count",
                "type_config": {"window": "3h", "threshold": 3},
                "title": "at least 3 failures in 3h",
                "notify": ["crea-engine", "legacy-webhook"],
                "evaluation_interval": "60s",
                "pending": "0s",
                "subject": "Cloud Run job ${job}: at least 3 failures in 3h",
                "message": "Job: ${job}\nRegion: ${region}\nExecutions: ${job_url}",
            },
            "no-completion-1h": {
                "type": "missing-completion",
                "type_config": {"window": "1h"},
                "title": "no completion in 1h",
                "notify": ["crea-engine"],
                "evaluation_interval": "60s",
                "pending": "300s",
                "subject": "Cloud Run job ${job}: no completion in 1h",
                "message": "Job: ${job}\nRegion: ${region}\nExecutions: ${job_url}",
            },
        },
        "adoptions": {
            "failures-3-in-3h": "projects/crea-aq-data/alertPolicies/8646926502829383821",
            "no-completion-1h": "projects/crea-aq-data/alertPolicies/17983602533958504063",
        },
    }


@pytest.fixture
def jobs():
    """Only the job fields and subscriptions exercised by these tests."""
    return [
        {"name": "cache-ncap"},
        {"name": "co2-counter", "alerts": ["execution-failed"]},
        {
            "name": "scrape-cpcb",
            "region": "asia-south1",
            "alerts": ["execution-failed"],
        },
        {
            "name": "data-test",
            "alerts": ["execution-failed", "no-completion-1h"],
        },
        {"name": "india-monthly-snapshots", "alerts": ["execution-failed"]},
        {"name": "scrape-mee", "alerts": ["execution-failed"]},
        {"name": "scrape-mefindo", "alerts": ["failures-3-in-3h"]},
        {"name": "episode-warm", "alerts": []},
        {"name": "missing-station-metadata"},
    ]


@pytest.fixture
def remote():
    """Minimal API fixtures, independent of any exported cloud snapshots."""

    def policy(policy_id, title, condition):
        name = f"projects/crea-aq-data/alertPolicies/{policy_id}"
        return {
            "name": name,
            "displayName": title,
            "enabled": True,
            "combiner": "OR",
            "conditions": [
                {
                    "name": name + "/conditions/1",
                    "displayName": "Existing condition",
                    **condition,
                }
            ],
            "notificationChannels": [
                "projects/crea-aq-data/notificationChannels/1",
            ],
            "documentation": {
                "mimeType": "text/markdown",
                "content": "Existing runbook",
            },
        }

    return [
        policy(
            "17983602533958504063",
            "Existing absence alert",
            {
                "conditionPrometheusQueryLanguage": {
                    "query": 'absent_over_time({job_name="data-test"}[1h])',
                    "duration": "300s",
                },
            },
        ),
        policy(
            "18395369557331192403",
            "CPCB scraper dropping stations",
            {
                "conditionPrometheusQueryLanguage": {
                    "query": "sum(increase(cpcb_warning_count[24h])) > 1",
                    "duration": "0s",
                },
            },
        ),
        policy(
            "4979212427382114607",
            "Existing shared failure alert",
            {
                "conditionMonitoringQueryLanguage": {
                    "query": (
                        "fetch cloud_run_job\n"
                        "| metric 'run.googleapis.com/job/completed_execution_count'\n"
                        '| filter(resource.job_name =~ "co2-counter|scrape-mee|scrape-cpcb|'
                        'data-test|episode-warm|india-monthly-snapshots")\n'
                        "| filter(metric.result == 'failed')"
                    ),
                    "duration": "0s",
                },
            },
        ),
        policy(
            "8646926502829383821",
            "Existing failure-count alert",
            {
                "conditionPrometheusQueryLanguage": {
                    "query": 'sum(increase({job_name="scrape-mefindo",result="failed"}[3h])) >= 3',
                    "duration": "0s",
                },
            },
        ),
    ]


def channels(config):
    return {
        name: {"name": name, "type": "slack", "enabled": True}
        for name in config["notifications"].values()
    }


def plan(config, jobs, remote):
    return m.make_plan(config, jobs, remote, channels(config))


class FakeAPI:
    def __init__(self, config, remote):
        self.remote = copy.deepcopy(remote)
        self.channel_data = channels(config)
        self.writes = []
        self.project = config["project"]

    def policies(self):
        return copy.deepcopy(self.remote)

    def channels(self, names):
        return {name: self.channel_data[name] for name in names}

    def create(self, policy):
        self.writes.append(("create", policy["userLabels"]["alert_group"]))
        p = copy.deepcopy(policy)
        p["name"] = f"projects/{self.project}/alertPolicies/{100 + len(self.writes)}"
        p["conditions"][0]["name"] = p["name"] + "/conditions/123"
        self.remote.append(p)

    def update(self, name, policy):
        self.writes.append(("update", name))
        self.remote = [p for p in self.remote if p["name"] != name]
        self.remote.append({**copy.deepcopy(policy), "name": name})

    def delete(self, name):
        self.writes.append(("delete", name))
        self.remote = [p for p in self.remote if p["name"] != name]


def test_initial_subscribers_and_determinism(config, jobs):
    desired = m.compile_policies(config, jobs)
    assert len(desired) == 3
    assert desired == m.compile_policies(config, list(reversed(jobs)))
    cpcb = desired["execution-failed"]
    assert (
        "^(scrape-cpcb)$"
        in cpcb["conditions"][0]["conditionMonitoringQueryLanguage"]["query"]
    )
    assert "${resource.label.location}" in cpcb["documentation"]["content"]
    assert len(cpcb["notificationChannels"]) == 2
    assert "episode-warm" not in json.dumps(desired)
    assert "missing-station-metadata" not in json.dumps(desired)
    hourly = desired["failures-3-in-3h"]
    assert (
        "[3h])) >= 3"
        in hourly["conditions"][0]["conditionPrometheusQueryLanguage"]["query"]
    )
    assert "consecutively" not in hourly["documentation"]["subject"]
    assert "${metric_or_resource.label.job_name}" in hourly["documentation"]["subject"]


@pytest.mark.parametrize("profile", ["failures-3-in-3h", "no-completion-1h"])
def test_promql_documentation_resolves_job_and_region_labels(config, jobs, profile):
    documentation = m.compile_policies(config, jobs)[profile]["documentation"]
    job = "${metric_or_resource.label.job_name}"
    region = "${metric_or_resource.label.location}"
    assert documentation["subject"] == (
        f"Cloud Run job {job}: {config['profiles'][profile]['title']}"
    )
    assert documentation["content"] == (
        f"Job: {job}\nRegion: {region}\nExecutions: "
        f"https://console.cloud.google.com/run/jobs/details/{region}/{job}"
        "/executions?project=crea-aq-data"
    )


def test_missing_jobs_evaluated_independently(config, jobs):
    jobs[0]["alerts"] = ["no-completion-1h"]
    p = m.compile_policies(config, jobs)["no-completion-1h"]
    query = p["conditions"][0]["conditionPrometheusQueryLanguage"]["query"]
    assert query.count("absent_over_time") == 2
    assert " or " in query
    assert 'job_name="data-test"' in query and 'job_name="cache-ncap"' in query
    assert "job_name=~" not in query


@pytest.mark.parametrize(
    "change",
    [
        "profile",
        "alias",
        "duration",
        "threshold",
        "duplicate",
        "template",
        "region",
        "type",
    ],
)
def test_invalid_configuration_fails_offline(config, jobs, change):
    if change == "profile":
        jobs[0]["alerts"] = ["unknown"]
    elif change == "alias":
        config["profiles"]["execution-failed"]["notify"] = ["unknown"]
    elif change == "duration":
        config["profiles"]["no-completion-1h"]["type_config"]["window"] = "never"
    elif change == "threshold":
        config["profiles"]["failures-3-in-3h"]["type_config"]["threshold"] = True
    elif change == "duplicate":
        jobs.append(jobs[0])
    elif change == "template":
        config["profiles"]["execution-failed"]["subject"] = "${unknown}"
    elif change == "region":
        jobs[0]["region"] = "invalid"
    else:
        config["profiles"]["execution-failed"]["type"] = "log-counter"
    with pytest.raises((ValueError, KeyError)):
        m.compile_policies(config, jobs)


def test_plan_adopts_exact_ids_preserves_conditions_and_labels(config, jobs, remote):
    remote[0]["userLabels"] = {"team": "data"}
    result = plan(config, jobs, remote)
    assert len(result["actions"]) == 3
    assert [a["action"] for a in result["actions"]].count("create") == 1
    for action in result["actions"]:
        if action["action"] == "update":
            assert (
                action["before"]["conditions"][0]["name"]
                == action["after"]["conditions"][0]["name"]
            )
    absence = next(
        a for a in result["actions"] if a["group"].startswith("no-completion")
    )
    assert absence["after"]["userLabels"]["team"] == "data"
    assert not any(
        a["name"] and a["name"].endswith("/" + m.UNMANAGED_FAILURE_POLICY)
        for a in result["actions"]
    )
    assert not any(
        a["name"] and a["name"].endswith("/18395369557331192403")
        for a in result["actions"]
    )


def test_owned_deletion_and_unmanaged_exclusion(config, jobs, remote):
    api = FakeAPI(config, remote)
    m.apply_plan(api, config, jobs)
    for job in jobs:
        job["alerts"] = [a for a in job.get("alerts", []) if a != "execution-failed"]
    deletion = m.live_plan(api, config, jobs)
    assert len(deletion["actions"]) == 1
    assert all(a["action"] == "delete" for a in deletion["actions"])
    m.apply_plan(api, config, jobs)
    assert not m.live_plan(api, config, jobs)["actions"]


def test_conflicting_ownership_and_duplicate_groups(config, jobs, remote):
    remote[0]["userLabels"] = {"managed_by": "another-manager"}
    with pytest.raises(ValueError, match="another manager"):
        plan(config, jobs, remote)
    remote[0]["userLabels"] = {"managed_by": m.OWNER, "alert_group": "group"}
    remote[1]["userLabels"] = dict(remote[0]["userLabels"])
    with pytest.raises(ValueError, match="duplicate"):
        plan(config, jobs, remote)


def test_disabled_channel_blocks_plan(config, jobs, remote):
    destinations = channels(config)
    next(iter(destinations.values()))["enabled"] = False
    with pytest.raises(ValueError, match="missing or disabled"):
        m.make_plan(config, jobs, remote, destinations)


def test_alert_only_changes_do_not_redeploy_jobs(jobs):
    deployed = [{k: v for k, v in job.items() if k != "alerts"} for job in jobs]
    assert run.check_diff(deployed, jobs) == {
        "inserted": None,
        "updated": None,
        "removed": None,
    }


def test_apply_stops_on_first_api_error(config, jobs, remote):
    api = FakeAPI(config, remote)

    def failed_create(policy):
        raise ValueError("creation failed")

    api.create = failed_create
    with pytest.raises(ValueError, match="creation failed"):
        m.apply_plan(api, config, jobs)
    assert api.writes == []


def test_delete_last_adopted_subscriber_then_opt_in_again(config, jobs, remote):
    api = FakeAPI(config, remote)
    m.apply_plan(api, config, jobs)
    hourly_job = next(j for j in jobs if j["name"] == "scrape-mefindo")
    hourly_job["alerts"] = []
    deletion = m.live_plan(api, config, jobs)
    assert [a["action"] for a in deletion["actions"]] == ["delete"]
    m.apply_plan(api, config, jobs)
    hourly_job["alerts"] = ["failures-3-in-3h"]
    recreation = m.live_plan(api, config, jobs)
    assert [a["action"] for a in recreation["actions"]] == ["create"]
    m.apply_plan(api, config, jobs)


def test_unknown_owned_group_deleted_but_portals_ignored(config, jobs, remote):
    portal = copy.deepcopy(remote[0])
    portal["name"] = "projects/crea-aq-data/alertPolicies/999"
    portal["userLabels"] = {"managed_by": "portal-terraform"}
    remote.append(portal)
    p = plan(config, jobs, remote)
    assert not any(a["name"] == portal["name"] for a in p["actions"])
    portal["userLabels"] = {
        "managed_by": m.OWNER,
        "alert_group": "retired--europe-west1",
    }
    p = plan(config, jobs, remote)
    assert any(
        a["action"] == "delete" and a["name"] == portal["name"] for a in p["actions"]
    )


def test_audit_changes_and_channel_order_do_not_invalidate_plan(config, jobs, remote):
    api = FakeAPI(config, remote)
    reviewed = m.live_plan(api, config, jobs)
    for p in api.remote:
        p["mutationRecord"] = {"mutateTime": "later"}
        p["notificationChannels"].reverse()
    assert reviewed == m.live_plan(api, config, jobs)


def test_channel_adapter_does_not_expose_secrets(config):
    api = m.MonitoringAPI(config["project"])
    name = config["notifications"]["legacy-webhook"]
    channel = {
        "name": name,
        "type": "webhook_tokenauth",
        "enabled": True,
        "labels": {"url": "https://example.invalid/private-path"},
        "sensitiveLabels": {"authToken": "test-secret"},
    }
    api.request = lambda *_: copy.deepcopy(channel)
    before = api.channels({name})
    assert "private-path" not in json.dumps(before)
    assert "test-secret" not in json.dumps(before)
    assert set(before[name]) == {"name", "type", "enabled"}


def test_adapter_pagination_and_write_masks(config):
    api = m.MonitoringAPI(config["project"])
    calls = []

    def request(method, resource, body=None):
        calls.append((method, resource, body))
        if method == "GET":
            return (
                {"alertPolicies": [{"name": "second"}]}
                if "pageToken=" in resource
                else {"alertPolicies": [{"name": "first"}], "nextPageToken": "+/="}
            )
        return {}

    api.request = request
    assert [p["name"] for p in api.policies()] == ["first", "second"]
    assert "pageToken=%2B%2F%3D" in calls[-1][1]
    api.update("projects/crea-aq-data/alertPolicies/123", {"enabled": False})
    assert "?updateMask=" in calls[-1][1]
    assert calls[-1][2]["name"].endswith("/123")
    api.delete("projects/crea-aq-data/alertPolicies/123")
    assert calls[-1][0] == "DELETE"


def test_apply_recomputes_config_instead_of_requiring_the_pr_plan(config, jobs, remote):
    api = FakeAPI(config, remote)
    preview = m.live_plan(api, config, jobs)
    assert api.writes == []
    next(j for j in jobs if j["name"] == "co2-counter")["alerts"] = []
    applied = m.apply_plan(api, config, jobs)
    assert applied != preview
    assert api.writes
    assert m.live_plan(api, config, jobs)["actions"] == []


def test_summary_is_just_a_list_of_changes():
    plan = {
        "actions": [
            {"action": "create", "before": None, "after": {"displayName": "New alert"}},
            {
                "action": "update",
                "before": {},
                "after": {"displayName": "Changed alert"},
            },
            {"action": "delete", "before": {"displayName": "Old alert"}, "after": None},
        ]
    }
    summary = m.summarize_plan(plan)
    assert "- Create: New alert" in summary
    assert "- Update: Changed alert" in summary
    assert "- Delete: Old alert" in summary
    assert "<details>" not in summary and "artifact" not in summary
    assert "No alert changes." in m.summarize_plan({"actions": []})


def test_summary_escapes_names():
    summary = m.summarize_plan(
        {
            "actions": [
                {
                    "action": "create",
                    "before": None,
                    "after": {"displayName": "<script>@someone"},
                },
            ]
        }
    )
    assert "<script>" not in summary and "@someone" not in summary


def test_apply_leaves_shared_failure_policy_and_cpcb_unchanged(config, jobs, remote):
    api = FakeAPI(config, remote)
    unmanaged = [
        p
        for p in remote
        if p["name"].endswith(("/4979212427382114607", "/18395369557331192403"))
    ]
    applied = m.apply_plan(api, config, jobs)
    assert len(applied["actions"]) == 3
    assert {a["action"] for a in applied["actions"]} == {"create", "update"}
    for original in unmanaged:
        assert next(p for p in api.remote if p["name"] == original["name"]) == original
        assert not any(name == original["name"] for _, name in api.writes)
    assert m.live_plan(api, config, jobs)["actions"] == []


def test_execution_policy_combines_regions_without_cross_matching_jobs(config, jobs):
    policy = m.compile_policies(config, jobs)["execution-failed"]
    query = policy["conditions"][0]["conditionMonitoringQueryLanguage"]["query"]
    assert policy["displayName"] == "cron_jobs / execution failed"
    assert (
        '(resource.location == "asia-south1" && resource.job_name =~ "^(scrape-cpcb)$")'
        in query
    )
    assert (
        '(resource.location == "europe-west1" && resource.job_name =~ "^(co2-counter|data-test|india-monthly-snapshots|scrape-mee)$")'
        in query
    )
    assert " || " in query
    assert (
        "${resource.label.location}/${resource.label.job_name}"
        in policy["documentation"]["content"]
    )


def test_promql_keeps_same_named_jobs_in_different_regions_separate(config):
    jobs = [
        {
            "name": "same-job",
            "region": region,
            "alerts": ["failures-3-in-3h", "no-completion-1h"],
        }
        for region in ["asia-south1", "europe-west1"]
    ]
    desired = m.compile_policies(config, jobs)
    assert len(desired) == 2
    failure = desired["failures-3-in-3h"]
    count_query = failure["conditions"][0]["conditionPrometheusQueryLanguage"]["query"]
    assert count_query.count("sum by (job_name, location)") == 2
    assert (
        'location="asia-south1"' in count_query
        and 'location="europe-west1"' in count_query
    )
    assert " or " in count_query
    assert (
        "${metric_or_resource.label.location}/${metric_or_resource.label.job_name}"
        in failure["documentation"]["content"]
    )
    absence = desired["no-completion-1h"]
    absence_query = absence["conditions"][0]["conditionPrometheusQueryLanguage"][
        "query"
    ]
    assert absence_query.count("absent_over_time") == 2
    assert (
        'location="asia-south1"' in absence_query
        and 'location="europe-west1"' in absence_query
    )
