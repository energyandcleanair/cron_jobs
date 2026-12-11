"""Compile job alert subscriptions and reconcile explicitly owned Monitoring policies.

Render/validate is offline. Plan lists changes; apply recomputes and applies them.
Cloud access uses gcloud's existing credentials;
no notification channel credentials are persisted or printed.
"""

import argparse
import copy
import html
import json
import re
import subprocess
import time
from pathlib import Path
from string import Template
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
OWNER = "cron-jobs-config"
LEGACY_ID = "4979212427382114607"
LEGACY_JOBS = (
    "co2-counter|scrape-mee|scrape-cpcb|data-test|episode-warm|india-monthly-snapshots"
)
METRIC = "run.googleapis.com/job/completed_execution_count"
FIELDS = (
    "displayName",
    "documentation",
    "conditions",
    "combiner",
    "enabled",
    "notificationChannels",
    "alertStrategy",
    "severity",
    "userLabels",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(Path(path).read_text())


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def duration(value, units="smhd", zero=False):
    require(
        isinstance(value, str) and re.fullmatch(r"[0-9]+[" + units + "]", value),
        f"Invalid duration: {value!r}",
    )
    seconds = int(value[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[value[-1]]
    require(seconds >= (0 if zero else 1), f"Invalid duration: {value!r}")
    return seconds


def validate(config, jobs):
    require(
        isinstance(config, dict)
        and {"project", "notifications", "profiles", "adoptions"} <= config.keys()
        and config.keys()
        <= {"project", "notifications", "profiles", "adoptions", "migrate_legacy"},
        "Monitoring config requires project, notifications, profiles and adoptions",
    )
    project = config["project"]
    require(
        type(config.get("migrate_legacy", False)) is bool,
        "migrate_legacy must be boolean",
    )
    require(project == "crea-aq-data", "This reconciler is restricted to crea-aq-data")
    aliases = config["notifications"]
    require(
        isinstance(aliases, dict) and aliases,
        "Notification aliases must be a nonempty object",
    )
    for alias, channel in aliases.items():
        require(
            re.fullmatch(r"[a-z][a-z0-9-]*", alias)
            and isinstance(channel, str)
            and re.fullmatch(
                rf"projects/{project}/notificationChannels/[0-9]+", channel
            ),
            f"Invalid notification alias: {alias}",
        )
    profiles = config["profiles"]
    require(
        isinstance(profiles, dict) and profiles, "Profiles must be a nonempty object"
    )
    common = {
        "type",
        "title",
        "notify",
        "evaluation_interval",
        "pending",
        "subject",
        "message",
    }
    for name, p in profiles.items():
        require(re.fullmatch(r"[a-z][a-z0-9-]*", name), f"Invalid profile name: {name}")
        require(isinstance(p, dict), f"Profile {name} must be an object")
        kind = p.get("type")
        require(
            kind in {"execution-failed", "failure-count", "missing-completion"},
            f"Unknown alert type: {kind}",
        )
        extra = (
            {"window"}
            if kind == "missing-completion"
            else {"window", "threshold"}
            if kind == "failure-count"
            else set()
        )
        require(
            common | extra <= p.keys()
            and p.keys() <= common | extra | {"severity", "auto_close"},
            f"Missing or unknown fields in profile {name}",
        )
        require(
            all(
                isinstance(p[k], str) and p[k] for k in ("title", "subject", "message")
            ),
            f"Profile {name} needs title, subject and message",
        )
        require(
            isinstance(p["notify"], list)
            and p["notify"]
            and all(isinstance(a, str) and a in aliases for a in p["notify"]),
            f"Unresolved notification alias in {name}",
        )
        require(
            len(set(p["notify"])) == len(p["notify"]),
            f"Duplicate notification alias in {name}",
        )
        require(
            p["evaluation_interval"] in ("30s", "60s", "120s", "300s"),
            "Unsupported evaluation interval",
        )
        pending = duration(p["pending"], "s", zero=True)
        require(pending % 30 == 0, "Pending duration must be a multiple of 30 seconds")
        if kind == "execution-failed":
            require(
                p["evaluation_interval"] == "60s",
                "MQL execution failures evaluate every minute",
            )
        if "window" in p:
            duration(p["window"])
        if kind == "failure-count":
            require(
                type(p["threshold"]) is int and p["threshold"] > 0,
                "Failure threshold must be a positive integer",
            )
        if "auto_close" in p:
            require(
                duration(p["auto_close"], "s") >= 1800,
                "Auto-close must be at least 1800 seconds",
            )
        require(
            p.get("severity", "") in ("", "CRITICAL", "ERROR", "WARNING"),
            "Invalid severity",
        )
        # Validate templates offline, before any writes or API calls.
        for field in ("subject", "message"):
            Template(p[field]).substitute(
                job="job", job_url="url", region="region", project=project
            )
    require(isinstance(jobs, list), "Job registry must be a list")
    seen = set()
    for job in jobs:
        require(isinstance(job, dict), "Job entry must be an object")
        name, region = job.get("name", ""), job.get("region") or "europe-west1"
        require(
            isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]*", name),
            "Invalid job name",
        )
        require(
            isinstance(region, str) and re.fullmatch(r"[a-z]+-[a-z]+[0-9]+", region),
            "Invalid region",
        )
        require((region, name) not in seen, f"Duplicate job: {region}/{name}")
        seen.add((region, name))
        alerts = job.get("alerts", [])
        require(
            isinstance(alerts, list)
            and all(isinstance(a, str) and a in profiles for a in alerts),
            f"Unknown alert profile on {name}",
        )
        require(len(alerts) == len(set(alerts)), f"Duplicate alert opt-in on {name}")
    adoptions = config["adoptions"]
    require(isinstance(adoptions, dict), "Adoptions must be an object")
    for key, resource in adoptions.items():
        require(
            isinstance(resource, str)
            and re.fullmatch(rf"projects/{project}/alertPolicies/[0-9]+", resource),
            "Invalid adoption ID",
        )
        require(
            key.split("--")[0] in profiles and resource.rsplit("/", 1)[-1] != LEGACY_ID,
            f"Invalid adoption group: {key}",
        )
    require(
        len(set(adoptions.values())) == len(adoptions),
        "A policy cannot be adopted twice",
    )


def compile_policies(config, jobs):
    validate(config, jobs)
    groups = {}
    for job in jobs:
        region = job.get("region") or "europe-west1"
        for profile in job.get("alerts", []):
            groups.setdefault((profile, region), []).append(job["name"])
    result = {}
    for (profile, region), names in sorted(groups.items()):
        names.sort()
        key = f"{profile}--{region}"
        require(len(key) <= 63, f"Group identity exceeds label length: {key}")
        p = config["profiles"][profile]
        kind = p["type"]
        selector = {
            "__name__": METRIC,
            "monitored_resource": "cloud_run_job",
            "project_id": config["project"],
            "location": region,
        }
        if kind == "execution-failed":
            # Preserve the legacy MQL aggregation, with exact job/region selectors.
            query = (
                "fetch cloud_run_job\n| metric '"
                + METRIC
                + "'\n"
                + "| filter(resource.location == "
                + json.dumps(region)
                + " && resource.job_name =~ "
                + json.dumps("^(" + "|".join(names) + ")$")
                + ")\n"
                + "| filter(metric.result == 'failed')\n"
                + "| group_by 1m, [failures: aggregate(value.completed_execution_count)]\n"
                + "| every 1m\n| condition val() > 0 '1'"
            )
            condition = {
                "conditionMonitoringQueryLanguage": {
                    "query": query,
                    "duration": p["pending"],
                    "trigger": {"count": 1},
                }
            }
            job_label = "${resource.label.job_name}"
        else:
            if kind == "failure-count":
                labels = ",".join(f"{k}={json.dumps(v)}" for k, v in selector.items())
                labels += ',result="failed",job_name=~' + json.dumps(
                    "^(" + "|".join(names) + ")$"
                )
                query = f"sum by (job_name) (increase({{{labels}}}[{p['window']}])) >= {p['threshold']}"
            else:
                # Equality selectors cause absent_over_time to retain job_name,
                # including when the job has never emitted a completion sample.
                expressions = []
                for name in names:
                    labels = ",".join(
                        f"{k}={json.dumps(v)}"
                        for k, v in {**selector, "job_name": name}.items()
                    )
                    expressions.append(f"absent_over_time({{{labels}}}[{p['window']}])")
                query = " or ".join(expressions)
            condition = {
                "conditionPrometheusQueryLanguage": {
                    "query": query,
                    "duration": p["pending"],
                    "evaluationInterval": p["evaluation_interval"],
                }
            }
            job_label = "${metric.label.job_name}"
        condition["displayName"] = p["title"]
        substitutions = {
            "job": job_label,
            "region": region,
            "project": config["project"],
            "job_url": f"https://console.cloud.google.com/run/jobs/details/{region}/{job_label}/executions?project={config['project']}",
        }
        strategy = {"notificationPrompts": ["OPENED"]}
        if "auto_close" in p:
            strategy["autoClose"] = p["auto_close"]
        policy = {
            "displayName": f"cron_jobs / {p['title']} / {region}",
            "combiner": "OR",
            "enabled": True,
            "conditions": [condition],
            "alertStrategy": strategy,
            "documentation": {
                "mimeType": "text/markdown",
                "subject": Template(p["subject"]).substitute(substitutions),
                "content": Template(p["message"]).substitute(substitutions),
            },
            "notificationChannels": sorted(
                {config["notifications"][a] for a in p["notify"]}
            ),
            "userLabels": {"managed_by": OWNER, "alert_group": key},
        }
        if p.get("severity"):
            policy["severity"] = p["severity"]
        result[key] = policy
    return result


def normalize(policy):
    """Writable fields only; ignore output-only audit records and API defaults."""
    p = {k: copy.deepcopy(policy[k]) for k in FIELDS if k in policy}
    p.setdefault("userLabels", {})
    p.setdefault("enabled", True)
    p["notificationChannels"] = sorted(p.get("notificationChannels", []))
    if not p.get("severity"):
        p.pop("severity", None)
    return p


def relevant_remote(config, remote, migrate):
    ids = set(config["adoptions"].values())
    if migrate:
        ids.add(f"projects/{config['project']}/alertPolicies/{LEGACY_ID}")
    return {
        p["name"]: normalize(p)
        for p in remote
        if p["name"] in ids or p.get("userLabels", {}).get("managed_by") == OWNER
    }


def make_plan(config, jobs, remote, channels, migrate=False):
    desired = compile_policies(config, jobs)
    used_channels = {c for p in desired.values() for c in p["notificationChannels"]}
    for channel in used_channels:
        require(
            channel in channels and channels[channel].get("enabled") is True,
            f"Notification channel missing or disabled: {channel}",
        )
    relevant = relevant_remote(config, remote, migrate)
    for policy in remote:
        labels = policy.get("userLabels", {})
        require(
            labels.get("alert_group") not in desired
            or labels.get("managed_by") == OWNER,
            "Desired group has conflicting ownership",
        )
    owned = {}
    for name, policy in relevant.items():
        labels = policy["userLabels"]
        if labels.get("managed_by") == OWNER:
            key = labels.get("alert_group")
            require(
                key and key not in owned, "Missing or duplicate owned group identity"
            )
            owned[key] = name
    actions = []
    for key, target in desired.items():
        adoption = config["adoptions"].get(key)
        name = owned.get(key)
        if adoption and adoption in relevant:
            require(not name or name == adoption, f"Conflicting adoption for {key}")
            old_owner = relevant[adoption]["userLabels"].get("managed_by")
            require(
                old_owner in (None, OWNER),
                f"Adoption owned by another manager: {adoption}",
            )
            if old_owner == OWNER:
                require(
                    relevant[adoption]["userLabels"].get("alert_group") == key,
                    "Adoption group mismatch",
                )
            name = adoption
        before = relevant.get(name) if name else None
        after = copy.deepcopy(target)
        if before is not None:
            require(
                len(before.get("conditions", [])) == 1,
                "Expected one condition in adopted/owned policy",
            )
            after["userLabels"] = {**before["userLabels"], **after["userLabels"]}
            condition_name = before["conditions"][0].get("name")
            if condition_name:
                after["conditions"][0]["name"] = condition_name
        if before != after:
            actions.append(
                {
                    "action": "update" if name else "create",
                    "group": key,
                    "name": name,
                    "before": before,
                    "after": after,
                }
            )
    for key, name in sorted(owned.items()):
        if key not in desired:
            actions.append(
                {
                    "action": "delete",
                    "group": key,
                    "name": name,
                    "before": relevant[name],
                    "after": None,
                }
            )
    for key, name in config["adoptions"].items():
        require(
            key in desired or name not in relevant or name in owned.values(),
            f"Unmanaged adoption has no subscribers: {key}",
        )
    if migrate:
        name = f"projects/{config['project']}/alertPolicies/{LEGACY_ID}"
        require(name in relevant, "Legacy policy missing; do not run migration mode")
        before = relevant[name]
        require(
            before["userLabels"].get("managed_by") in (None, "manual"),
            "Legacy policy has conflicting ownership",
        )
        after = copy.deepcopy(before)
        require(len(after.get("conditions", [])) == 1, "Unexpected legacy conditions")
        condition = after["conditions"][0].get("conditionMonitoringQueryLanguage", {})
        query = condition.get("query", "")
        original = f'"{LEGACY_JOBS}"'
        require(
            original in query or '"episode-warm"' in query,
            "Legacy query changed; review migration manually",
        )
        already_migrated = (
            before["userLabels"].get("managed_by") == "manual"
            and before["displayName"] == "Unmanaged / episode-warm / execution failed"
            and original not in query
        )
        # Coverage must exist before the one-time transfer, but future opt-outs
        # must remain possible after the legacy policy is unmanaged.
        for job in jobs:
            if not already_migrated and job["name"] in set(LEGACY_JOBS.split("|")) - {
                "episode-warm"
            }:
                require(
                    "execution-failed" in job.get("alerts", []),
                    f"Migration would remove coverage for {job['name']}",
                )
        expected_jobs = set(LEGACY_JOBS.split("|")) - {"episode-warm"}
        require(
            already_migrated
            or expected_jobs
            <= {j["name"] for j in jobs if "execution-failed" in j.get("alerts", [])},
            "Legacy replacement subscribers missing",
        )
        condition["query"] = query.replace(original, '"episode-warm"')
        after["displayName"] = "Unmanaged / episode-warm / execution failed"
        after["userLabels"]["managed_by"] = "manual"
        if before != after:
            actions.append(
                {
                    "action": "legacy-update",
                    "group": None,
                    "name": name,
                    "before": before,
                    "after": after,
                }
            )
    return {
        "project": config["project"],
        "migrate_legacy": migrate,
        "actions": actions,
    }


class MonitoringAPI:
    """Small REST adapter using gcloud credentials; no extra runtime packages."""

    def __init__(self, project):
        self.project = project
        self.token = None
        self.token_time = 0

    def request(self, method, resource, body=None):
        if self.token is None or time.monotonic() - self.token_time > 1800:
            result = subprocess.run(
                ["gcloud", "auth", "print-access-token", "--quiet"],
                capture_output=True,
                text=True,
            )
            require(
                result.returncode == 0 and result.stdout.strip(),
                "gcloud authentication failed; check the existing login",
            )
            self.token = result.stdout.strip()
            self.token_time = time.monotonic()
        request = Request(
            "https://monitoring.googleapis.com/v3/" + resource,
            data=canonical(body).encode() if body is not None else None,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
            method=method,
        )
        try:
            with urlopen(request, timeout=60) as response:
                return json.load(response)
        except HTTPError as exc:
            # Never include response bodies: channel responses can contain credentials.
            raise ValueError(
                f"Monitoring {method} failed with HTTP {exc.code}"
            ) from None

    def policies(self):
        result, token = [], ""
        while True:
            response = self.request(
                "GET",
                f"projects/{self.project}/alertPolicies?pageSize=1000"
                + ("&pageToken=" + quote(token, safe="") if token else ""),
            )
            result.extend(response.get("alertPolicies", []))
            token = response.get("nextPageToken")
            if not token:
                return result

    def channels(self, names):
        result = {}
        for name in sorted(names):
            channel = self.request("GET", name)
            result[name] = {
                k: channel[k] for k in ("name", "type", "enabled") if k in channel
            }
        return result

    def create(self, policy):
        return self.request("POST", f"projects/{self.project}/alertPolicies", policy)

    def update(self, name, policy):
        return self.request(
            "PATCH", name + "?updateMask=" + ",".join(FIELDS), {**policy, "name": name}
        )

    def delete(self, name):
        return self.request("DELETE", name)


def live_plan(api, config, jobs, migrate=False):
    desired = compile_policies(config, jobs)
    channel_ids = {c for p in desired.values() for c in p["notificationChannels"]}
    return make_plan(config, jobs, api.policies(), api.channels(channel_ids), migrate)


def apply_plan(api, config, jobs, migrate=False):
    """Recompute and apply current config; the PR comment is informational."""
    plan = live_plan(api, config, jobs, migrate)
    for action in plan["actions"]:
        kind = action["action"]
        if kind == "legacy-update":
            check = live_plan(api, config, jobs, True)
            require(
                all(a["action"] == "legacy-update" for a in check["actions"]),
                "Replacement policies are not verified; legacy policy left unchanged",
            )
        if kind == "create":
            api.create(action["after"])
        elif kind == "delete":
            api.delete(action["name"])
        else:
            api.update(action["name"], action["after"])
    require(
        not live_plan(api, config, jobs, migrate)["actions"],
        "Post-apply drift detected",
    )
    return plan


def summarize_plan(plan):
    lines = ["<!-- cron-jobs-monitoring-plan -->", "### Alert changes", ""]
    labels = {
        "create": "Create",
        "update": "Update",
        "delete": "Delete",
        "legacy-update": "Update legacy policy",
    }
    for action in plan["actions"]:
        policy = action["after"] or action["before"]
        name = html.escape(policy["displayName"]).replace("@", "@\u200b")
        lines.append(f"- {labels[action['action']]}: {name}")
    if not plan["actions"]:
        lines.append("No alert changes.")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "render", "plan", "apply"))
    parser.add_argument("--config", type=Path, default=ROOT / "monitoring/config.json")
    parser.add_argument("--jobs", type=Path, default=ROOT / "cloud_run_config.json")
    parser.add_argument(
        "--summary-file",
        type=Path,
        help="Write a short Markdown list of changes",
    )
    parser.add_argument(
        "--migrate-legacy",
        action="store_true",
        help="Include one-time episode-warm legacy narrowing",
    )
    args = parser.parse_args()
    try:
        config, jobs = read_json(args.config), read_json(args.jobs)
        desired = compile_policies(config, jobs)
        if args.command == "validate":
            print(f"Valid configuration: {len(desired)} policy groups")
        elif args.command == "render":
            print(json.dumps(desired, indent=2))
        else:
            api = MonitoringAPI(config["project"])
            migrate = args.migrate_legacy or config.get("migrate_legacy", False)
            if args.command == "apply":
                plan = apply_plan(api, config, jobs, migrate)
            else:
                plan = live_plan(api, config, jobs, migrate)
            summary = summarize_plan(plan)
            if args.summary_file:
                args.summary_file.write_text(summary)
            print(summary)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(1, f"Monitoring error: {exc}\n")


if __name__ == "__main__":
    main()
