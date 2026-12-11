# Managing job alerts

Job subscriptions are in [`_config/cloud_run_config.json`](../_config/cloud_run_config.json).
Alert profiles and notification destinations are in
[`_config/monitoring/config.json`](../_config/monitoring/config.json).

## Choose a job's alerts

Set the `alerts` field on an existing job definition:

```json
"alerts": ["execution-failed", "no-completion-1h"]
```

| Profile | When it alerts |
| --- | --- |
| `execution-failed` | A completed execution fails. |
| `failures-3-in-3h` | At least three failures occur within three hours; successes between them do not reset the count. |
| `no-completion-1h` | No completion samples arrive for one hour, and that condition persists for five minutes. Failed executions also count as completions. |

A job can select multiple profiles. Remove a profile to opt out of it; omit
`alerts` or use `[]` to opt out entirely. Removing a job definition also removes
its subscriptions. Each profile produces one policy across all subscribed jobs
and regions, while keeping failures identifiable by job and region. If its last
subscriber opts out, the policy is deleted.

## Change or add a profile

Edit the profile in the `profiles` map to change its threshold, timing, message
or destinations for **every job using it**. For a different threshold on only
some jobs, copy the profile under a new name and opt those jobs into the copy.
Keep the profile name stable when only changing its wording or settings.

`type` selects the behavior implemented in Python. `type_config` holds its
parameters: `{}` for `execution-failed`, `window` and `threshold` for
`failure-count`, or `window` for `missing-completion`. Shared Google Monitoring
settings (`pending`, `evaluation_interval`, `severity`, `auto_close`) and
notification fields stay at the profile root.

For example, add this entry to `profiles`:

```json
{
  "failures-5-in-6h": {
    "type": "failure-count",
    "title": "at least 5 failures in 6h",
    "type_config": {
      "window": "6h",
      "threshold": 5
    },
    "pending": "0s",
    "evaluation_interval": "60s",
    "notify": ["crea-engine"],
    "subject": "Cloud Run job ${job}: at least 5 failures in 6h",
    "message": "Job: ${job}\nRegion: ${region}\nExecutions: ${job_url}"
  }
}
```

Then add `"failures-5-in-6h"` to the relevant jobs' `alerts` lists. Supported
profile types are `execution-failed`, `failure-count` and `missing-completion`;
copy an existing profile of the appropriate type as a starting point.

Message templates support `${job}`, `${region}`, `${project}` and `${job_url}`.
The execution link uses the affected job's region. `severity` and `auto_close`
are optional; auto-close controls incident closure, not notification reminders.

## Choose notification destinations

A profile's `notify` list selects aliases from the `notifications` map:

```json
"notify": ["crea-engine"]
```

To add a destination, create or find its channel in Google Cloud Monitoring,
add its resource name (`projects/crea-aq-data/notificationChannels/<id>`) under a
new alias in `notifications`, and reference that alias in the profile. Editing
an alias changes the destination for all profiles using it. Store only channel
resource names here; channel credentials stay in Google Cloud.

## Review and deploy

1. Edit the job subscriptions or Monitoring config and open a PR.
2. Review the change-list comment from `plan-alerts`.
3. Merge to `main`. `update-jobs` deploys jobs and schedules, then `update-alerts`
   recomputes and applies the current alert config. The PR comment is a preview.

For a manual run, open **Actions → Cloud Run Workflow → Run workflow** on
`main`. Choose `plan` to preview alerts, or `apply` to deploy jobs and alerts.
Cloud plans run for same-repository PRs; fork PRs need a maintainer branch.

From the repository root, validate or preview locally:

```sh
python _config/update_monitoring.py validate
python _config/update_monitoring.py render
python _config/update_monitoring.py plan
```

`validate` and `render` are offline. `plan` reads Google Cloud using the existing
gcloud login. Change managed policies through config so subsequent deployments
do not overwrite console edits.

CPCB metadata warnings, portal alerts and the existing shared failure policy
remain outside this updater. The shared policy's cutover is a separate manual
action; `episode-warm` and its portal-owned resources stay managed in
`portal-indonesia`.
