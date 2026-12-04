# aws-ec2-rightsize-advisor

[![ci](https://github.com/moveeeax/aws-ec2-rightsize-advisor/actions/workflows/ci.yml/badge.svg)](https://github.com/moveeeax/aws-ec2-rightsize-advisor/actions/workflows/ci.yml)
[![python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)](pyproject.toml)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Reads CloudWatch metrics for running EC2 instances and says which ones are the
wrong size, what to move them to, and what the change is worth per month.
Read-only: `Describe*`, `GetMetricData`, `pricing:GetProducts`, nothing else.

Every account I have cleaned up had the same shape — a handful of instances
chosen by someone guessing in week one, never revisited, running at 5% CPU for
two years. The data to fix that is already in CloudWatch and free to read. What
is usually missing is the next step: a concrete target type, the window the
recommendation rests on, and an explicit refusal when the data is too thin to
support one.

```console
$ aws-ec2-rightsize-advisor --dry-run-from fixtures/account.json --days 30
INSTANCE             TYPE         ->    PROPOSED    KIND                MONTHLY  WHY
-------------------  -----------  ----  ----------  ------------------  -------  ----
i-0a1f3c7d9e1b24680  m6i.2xlarge  ->    m6i.xlarge  OVERSIZED_CPU       $138.99  p95 CPU stayed under 10% for 30 days
i-0d4b6c0d8e3f59124  m5.xlarge    ->    m6i.xlarge  GENERATION_BEHIND   $17.23   m6i.xlarge is the same size and prices lower per hour
i-0a7e9f3a1b6c82457  t3.small     stop  -           IDLE_CANDIDATE      $15.77   no measurable work in the window: stop it rather than shrink it
i-0b2e4d8a6f3c15792  t3.micro     ->    t3.small    UNDERSIZED          -$7.88   sustained credit exhaustion while running at or above baseline
i-0b8f0a4b2c7d93568  r6i.xlarge   --    r6i.large   MEMORY_BLIND        -        memory headroom insufficient
i-0c3a5b9c7d2e48013  t3.large     ->    m6i.large   BURSTABLE_MISMATCH  -$6.42   burstable instance running steadily above its baseline
i-0c9a1b5c3d8e04679  c6i.large    --    -           INSUFFICIENT_DATA   -        metric coverage 23% is below the 80% minimum
i-0e5c7d1e9f4a60235  m6i.4xlarge  --    -           INSUFFICIENT_DATA   -        instance is 2.8 days old, shorter than the 30-day window
i-0f6d8e2f0a5b71346  r6i.2xlarge  --    r6i.xlarge  MEMORY_BLIND        -        no memory metric

5 recommendation(s), estimated $171.99/month
4 instance(s) reported but not recommended (INSUFFICIENT_DATA, MEMORY_BLIND)
```

That run needs no AWS account and no credentials. The fixture pins its own
clock, so the output above is reproducible byte for byte.

## Install

```console
$ pip install 'aws-ec2-rightsize-advisor[aws] @ git+https://github.com/moveeeax/aws-ec2-rightsize-advisor'
```

The base install has zero dependencies and can replay fixtures. The `aws`
extra pulls in `boto3` for live collection.

## Usage

```console
$ aws-ec2-rightsize-advisor --region eu-central-1 --days 30
$ aws-ec2-rightsize-advisor --all-regions --min-savings 20 --format json > rightsize.json
$ aws-ec2-rightsize-advisor --region eu-central-1 --explain i-0abc123def4567890
```

Exit codes are the contract: `0` nothing to recommend, `1` there are
recommendations, `2` the tool could not look (bad credentials, unreadable
fixture, a window below the minimum). So a scheduled job can gate on `1` and
alert on `2` — see `examples/weekly-rightsize.yml`.

Useful flags: `--tag KEY=VALUE`, `--instance-id`, `--asg` to narrow scope;
`--cpu-low`, `--cpu-high`, `--idle-cpu`, `--mem-high`, `--min-coverage` to argue
with the thresholds; `--format table|json|csv`, `--sort savings|instance|type`,
`--min-savings`, `--evidence`; `--ignore-rule KIND` to switch a rule off;
`--price TYPE=USD_PER_HOUR` to supply a price the Pricing API would not give.

## How it works

One `GetMetricData` call per 500 queries, not one `GetMetricStatistics` call per
instance — an account with 300 instances is otherwise a thousand API calls and a
throttle. Each instance becomes a frozen `InstanceSample`, and every rule is a
pure function from that sample to at most one recommendation. No rule can reach
an AWS client, which is why the whole engine is table-tested against fixtures.

| Rule | Fires when | Proposes |
| --- | --- | --- |
| `OVERSIZED_CPU` | p95 CPU under `--cpu-low` for the whole window | next size down in the same family |
| `IDLE_CANDIDATE` | p95 CPU under `--idle-cpu` and network under the floor | stop it, do not shrink it |
| `UNDERSIZED` | p95 CPU over `--cpu-high`, or sustained credit exhaustion | next size up |
| `BURSTABLE_MISMATCH` | a t-family instance running steadily above its baseline | the fixed-performance equivalent |
| `GENERATION_BEHIND` | a same-size successor prices lower per hour | the swap |
| `MEMORY_BLIND` | a shrink is justified on CPU but memory cannot confirm it | nothing — reported, not recommended |
| `INSUFFICIENT_DATA` | instance younger than the window, or coverage under `--min-coverage` | nothing — reported, not recommended |

The first matching rule wins, in that order: data quality first, then anything
arguing for more capacity, then anything arguing for less, then the free swap.

Two kinds, `MEMORY_BLIND` and `INSUFFICIENT_DATA`, are reports about missing
evidence rather than advice. They never enter the savings total and never set
the gating exit code. A shrink halves the memory, and without `mem_used_percent`
from the CloudWatch agent that is a guess — a guess about memory is how you page
out a database at 03:00.

No price table is bundled on purpose. A hardcoded price list is wrong the week
after it ships, and a wrong price turns a recommendation into a bad argument.
Prices come from the Pricing API, cached under
`$XDG_CACHE_HOME/aws-ec2-rightsize-advisor` for a week; a type with no price
keeps its recommendation and prints `no price` instead of a number. The
`--dry-run-from` fixtures carry their own synthetic prices, which is why the
output above is stable.

## Auditing a recommendation

`--explain` prints every metric the rules read and every rule's verdict,
including the ones that did not fire:

```console
$ aws-ec2-rightsize-advisor --dry-run-from fixtures/account.json --days 30 --explain i-0b2e4d8a6f3c15792
i-0b2e4d8a6f3c15792  t3.micro  eu-central-1  (batch-runner)
  launched      2026-03-02T14:40:00+00:00 (276.9 days ago)
  shape         2 vCPU / 1 GiB, burstable, 10% baseline
  window        30 days at 300s, 8640/8640 datapoints (100%)
  cpu           avg 15.2%  p95 24.1%  max 41.0%
  memory        58.0% p95
  credits       CPUCreditBalance [288.0, 241.5, 198.0 ... 44.0, 12.5, 3.0] (8 points)
  thresholds    cpu_low 10%  cpu_high 80%  idle 2%  min_coverage 80%
  price         $0.0108/h = $7.88/mo

  [ ] INSUFFICIENT_DATA
  [x] UNDERSIZED -> t3.small: sustained credit exhaustion while running at or above baseline
        - p95 CPU 24.1% over a 30-day window
        - CPUCreditBalance [288.0, 241.5, 198.0 ... 44.0, 12.5, 3.0] (8 points)
        - credit balance fell from 288.0 to 3.0
        - average CPU 15.2% at or above the 10% baseline
```

A negative monthly delta is a real answer, not a bug. Moving off the burstable
family costs money and is still sometimes the right call — the instance was
paying for credits it never banked and getting throttled anyway.

## One note on the window

`--days` has a hard floor of 7 and defaults to 14. A two-week window across a
quarter-end is already weak evidence; three days is none at all. The tool
refuses rather than guesses:

```console
$ aws-ec2-rightsize-advisor --dry-run-from fixtures/account.json --days 3
error: --days 3 is below the 7-day minimum; a shorter window is not evidence
```

The same instinct drives `--min-coverage`: an instance that only reported
metrics for a quarter of the window gets `INSUFFICIENT_DATA` with the coverage
it actually found, not a confident recommendation built on a gap.

## The instance type table

`src/ec2rightsize/data/instance-types.json` is a bundled subset: the m/c/r
families across the current generations, plus every burstable size with its
baseline. Regenerate it with `python scripts/gen_instance_types.py`; CI fails if
the committed file drifts from the generator. Live runs can replace it with
`--types-file` built from `ec2 describe-instance-types`.

## Permissions

`examples/readonly-policy.json` is the whole policy: `ec2:Describe*`,
`cloudwatch:GetMetricData`, `cloudwatch:ListMetrics`, `pricing:GetProducts`.
Nothing in this tool can stop, resize or tag anything.

## Development

```console
$ python3.12 -m venv .venv && . .venv/bin/activate
$ pip install -e '.[dev]'
$ pytest && ruff check .
```

## License

MIT
