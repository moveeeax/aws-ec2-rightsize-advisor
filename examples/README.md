# examples

- `weekly-rightsize.yml` — a scheduled GitHub Actions workflow that runs the
  advisor against a live account and goes red when there are recommendations
  worth more than $25/month.
- `readonly-policy.json` — the complete IAM policy the advisor needs. If you
  can attach anything narrower and still get metrics, open an issue.

For a run with no AWS account at all, replay the captured fixture:

```console
$ aws-ec2-rightsize-advisor --dry-run-from fixtures/account.json --days 30
```
