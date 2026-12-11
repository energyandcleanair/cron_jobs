# Google Cloud alert investigation

Inspected live in `crea-aq-data` on 11 December 2026 using read-only gcloud
commands. The CREA handbook checkout was clean on `main` and matched
`origin/main` after fetching. No cloud configuration was changed.

## How notifications work today

Cloud Monitoring evaluates policies independently of this repo. Cloud Run
publishes completed-execution metrics; Cloud Logging also produces a custom
counter for CPCB warnings. Policies open Monitoring incidents when their
conditions match and send notifications through existing channels.

At the time of the initial inspection, this repo reconciled Cloud Run Jobs and Cloud Scheduler only:
`_config/update_cloud_run.py` does not create or update metrics, alert policies
or notification channels. Editing a job or adding a new job does not update
alert coverage. The 66 job definitions and the alert job lists are independent.

Seven enabled Monitoring policies were returned. Four are pipeline policies
listed below. Three will be adopted; CPCB metadata warnings remain unmanaged:

| Policy ID and name | Actual trigger | Notification destinations |
| --- | --- | --- |
| `4979212427382114607` — Regular jobs: any single failure | Failed completed executions, aggregated every minute, for `co2-counter`, `scrape-mee`, `scrape-cpcb`, `data-test`, `episode-warm`, `india-monthly-snapshots`; no additional pending duration | `#log-crea-engine` and `slack-webhook` |
| `8646926502829383821` — Hourly jobs: three failures in three hours | PromQL increase in failed executions over three hours, summed by job, at least 3; **only `scrape-mefindo`**; evaluated every minute | `#log-crea-engine` and `slack-webhook` |
| `17983602533958504063` — data-test job: didn't run | No completed-execution metric samples for `data-test` over one hour, with that condition persisting for five minutes; evaluated every minute | `#log-crea-engine` and `slack-webhook` |
| `18395369557331192403` — CPCB scraper dropping stations | Sum of the 24-hour increase in the custom log counter is greater than 1; evaluated every 30 seconds | `#log-crea-engine` |

All four explicitly request notifications on incident opening. None configures
periodic notification reminders. The regular and hourly failure policies
specify seven-day auto-close settings; this is not a reminder interval.

The CPCB counter is `logging.googleapis.com/user/scraper-cpcb-missing-station-metadata`.
It counts log entries matching:

```text
resource.type="cloud_run_job" AND textPayload:"Dropping CPCB stations with information"
```

This counts warning entries, not stations. It has no job-name or region
restriction. The other custom log metric, `epa-key`, is not referenced by any
of the seven policies returned and is outside the proposed adoption.

The three other policies belong to portal operations and should remain outside
this repo's reconciliation:

| Policy ID | Name | Ownership evidence |
| --- | --- | --- |
| `3411973489799262488` | Episodes: errors (5xx, unexpected 404, crashes, warmer) | Last modified by `episode-terraform@crea-aq-data.iam.gserviceaccount.com` |
| `4254400420335658772` | Episodes: portal or API down (uptime) | Last modified by a human; portal uptime checks, ownership should be confirmed in the Episodes repo |
| `8413830874540068047` | portal-india export job failed | Created and last modified by `portal-india-terraform@crea-aq-data.iam.gserviceaccount.com` |

The Episodes policies send to `#log-episodes` and Hubert's email; the India
export policy sends to Hubert's email. `episode-warm` also appears in the
regular-jobs failure policy, so there is overlapping coverage across repos.

## Existing channels and delivery limits

- Pipeline Slack channel: `projects/crea-aq-data/notificationChannels/12569261794023848351`.
- Pipeline webhook: `projects/crea-aq-data/notificationChannels/2681634849152159096`.
  Its display name is `slack-webhook`, but its destination host is
  `dbf1-82-174-203-87.ngrok-free.app`. This is an external forwarding endpoint,
  not a direct Slack hostname. Its downstream behavior and delivery were not
  verified. The full URL and authentication fields were not saved or printed.
- Both channels are enabled. Configuration inspection does not establish that
  messages are delivered. No test notifications were sent.
- Other enabled channels include portal Slack, billing Slack and individual
  email destinations. A billing channel's existence does not establish a
  billing budget alert; billing budgets were not inspected.

## Behavior to review separately from adoption

1. Coverage is narrow: only six of the 66 repo job names appear explicitly in the
   failure policies (five regular jobs excluding the externally managed
   `episode-warm`, plus `scrape-mefindo`). For example, hourly
   `scrape-cpcb-delhi`, `scrape-bmkg`, `scrape-mefindo-hourly` and
   `scrape-mefindo-processing` have no explicit failed-execution coverage in
   these policies. This does not rule out application-level notifications.
2. The hourly alert's subject says "consecutively", but the query counts
   failures in a rolling window regardless of intervening successes. PromQL
   `increase` is an extrapolated counter increase, not an exact execution ledger.
3. The data-test absence policy detects missing completion samples, not failure
   to start or lack of successful data validation. Failed executions can
   produce completion samples too. An hourly schedule and a one-hour lookback
   leave little allowance for execution time and telemetry delay; inspect
   actual timing before choosing a different window.
4. Regular failure notifications construct every job URL with `europe-west1`.
   `scrape-cpcb` is configured in `asia-south1`, so its link is wrong.
5. Hourly notifications use `${resource.label.job_name}` after a PromQL
   aggregation retaining `job_name`. Confirm rendered messages preserve this
   value before depending on the subject and link. No delivered messages were
   inspected.
6. The CPCB threshold is more than one warning entry in 24 hours, not "any
   station dropped". Confirm that is the intended sensitivity.
7. The regular failure policy uses MQL. Google ended MQL support and new-console
   authoring on 22 July 2025, but existing policies and API authoring continue
   to work. Preserve it for adoption, then consider a separate PromQL migration.

## Managing alerts from this repo

`_config/update_monitoring.py` compiles job subscriptions into Cloud Monitoring
policies, compares them with live configuration, and creates, updates or deletes
managed policies. `plan` only lists changes; `apply` computes a fresh plan and
applies it. PR comments are informational, not saved deployment plans.

### Configuration

Add profiles to a job in `_config/cloud_run_config.json`:

```json
"alerts": ["execution-failed", "no-completion-1h"]
```

Omitting `alerts`, or setting it to `[]`, opts out. Profiles and notification
aliases live in `_config/monitoring/config.json`. Jobs select named profiles
without per-job overrides; define another profile for a different threshold.

| Type | Settings | Meaning |
| --- | --- | --- |
| `execution-failed` | `pending`, `evaluation_interval` (must be `60s`) | MQL failure aggregation at one-minute intervals |
| `failure-count` | `window`, positive integer `threshold`, `pending`, `evaluation_interval` | PromQL failed-execution increase in a rolling window, summed per job |
| `missing-completion` | `window`, `pending`, `evaluation_interval` | PromQL absence evaluated independently for each job |

Profiles require `title`, `subject`, `message` and a nonempty `notify` alias list.
`severity` and `auto_close` are optional. Windows accept positive integer seconds,
minutes, hours or days (`3h`, for example). Pending uses seconds in multiples of
30; evaluation intervals are `30s`, `60s`, `120s` or `300s`. Auto-close uses seconds
and must be at least `1800s`. Severity is `CRITICAL`, `ERROR` or `WARNING`.

Templates support `${job}`, `${job_url}`, `${region}` and `${project}`; `$$` is a
literal dollar sign. The compiler supplies the job label and correct regional
Cloud Run URL. `notify` aliases resolve to existing channel IDs through the
`notifications` map. Cloud Monitoring delivers notifications; this repo does
not create channels or store their credentials.

Jobs with the same profile share one policy across regions. Queries match each
job only in its configured region and retain job and location labels, so failures
remain separately identifiable and notification links point to the correct
region. Ownership labels are `managed_by=cron-jobs-config` and
`alert_group=<profile>`. Changing
subscribers updates the group; removing its last subscriber deletes that owned
policy. Explicit adoption IDs allow updating the two existing policies in place.
Condition IDs and unrelated labels are preserved. Alert-only changes do not
cause Cloud Run or Scheduler updates.

Initial subscriptions cover the existing six repo job names and produce three
policies: execution failures across Europe and India, three failures in three
hours, and the data-test absence alert. Existing thresholds and notification destinations are
retained. **CPCB metadata warnings, their metric, portal policies and unrelated
policies remain unmanaged.** Local snapshots are git-ignored and are not used
by tests or deployment.

### CI

The existing `.github/workflows/cloud-run-workflow.yml` handles jobs and alerts
in three jobs:

- `update-jobs` tests and deploys Cloud Run jobs and schedules on `main`.
- `update-alerts` runs after `update-jobs` succeeds and applies current alert config.
- `plan-alerts` tests and plans alerts on PRs, then posts the change-list comment.
  It also handles manual alert plans.

Event behavior:

- **PR:** skip Cloud Run/Scheduler deployment, run alert `plan` and create or update one bot comment listing policies to
  create, update or delete. No diff, artifact or approval metadata is stored.
- **Push to `main`:** deploy Cloud Run jobs and schedules, then run alert
  `apply`, recomputing the changes from the current
  config and cloud state. Merging is approval; the PR comment does not gate or
  constrain the apply. Direct pushes to `main` also run it.
- **Manual dispatch on `main`:** `apply` (the default) deploys jobs and applies
  alerts; `plan` only lists alert changes. Tests run in both cases.

The branch and merged configuration are assumed to produce the intended result.
There is no commit matching or stale-plan rejection. Partial failures can be
retried: each apply reads live configuration again. Apply verifies no remaining
drift afterward. The existing shared failure policy is outside reconciliation.

Authenticated PR plans run for same-repository branches. Fork PRs still get the
regular Tests workflow and need a maintainer branch for a cloud plan. The jobs
use Workload Identity Federation as
`github-actions@crea-aq-data.iam.gserviceaccount.com`. Its trust must permit
these same-repository PR runs and `main` runs. Keep GitHub's fork write-token
setting disabled. No separate trusted-commenter bootstrap is needed.

Before rollout, verify the account has `roles/monitoring.viewer` and
`roles/monitoring.alertPolicyEditor`, or equivalent custom permissions. The
workflow also needs PR-comment write permission. No IAM grants are made by this
implementation. Cloud policy writes and notification delivery have not been
exercised; the generated queries were accepted by the live read-only query APIs.

### Initial migration

The first PR comment lists three automatic changes:

1. One new execution-failure policy covering both Europe and India.
2. Updates adopting and renaming the existing failure-count and absence policies.

The existing shared failure policy (`4979212427382114607`) is left unchanged.
After verifying the generated replacements, narrow that policy to `episode-warm`
only, rename it, and label it unmanaged **manually** as a separate action.
There is no migration flag, CLI option or updater code for this cutover. Until
that manual step, the shared policy continues covering the migrated jobs too.
CPCB metadata warnings and portal policies also remain unchanged.

The user has authorized merge as approval for this repo's CI deployment.
No cloud resources have been changed during implementation.

### Local commands

```sh
python _config/update_monitoring.py validate
python _config/update_monitoring.py render
python _config/update_monitoring.py plan
python _config/update_monitoring.py plan --summary-file /tmp/monitoring-changes.md
# Apply recomputes from current config; it does not consume a saved plan.
python _config/update_monitoring.py apply
python -m pytest -q _config
```

The script uses gcloud's existing login for the Monitoring REST API and needs
no additional Python packages. Tests use in-memory cloud APIs and synthetic
policy fixtures.

## Reproducing the inspection

```sh
gcloud monitoring policies list --project=crea-aq-data --format=json
gcloud logging metrics list --project=crea-aq-data --format=json
gcloud beta monitoring channels list --project=crea-aq-data \
  --format='json(name,displayName,type,labels.channel_name,enabled)'
gcloud projects get-iam-policy crea-aq-data \
  --flatten='bindings[].members' \
  --filter='bindings.members:github-actions@crea-aq-data.iam.gserviceaccount.com' \
  --format='table(bindings.role)'
```

Do not dump unfiltered channel definitions: webhook URLs and channel tokens
can contain secrets. This investigation did not inspect incidents, live metric
time series, application notification code, billing budget resources or the
portal Terraform state.

References: [Managing alert policies by API](https://docs.cloud.google.com/monitoring/alerts/using-alerting-api),
[MQL status](https://docs.cloud.google.com/stackdriver/docs/deprecations/mql),
[metric alert behavior](https://docs.cloud.google.com/monitoring/alerts/concepts-indepth).
