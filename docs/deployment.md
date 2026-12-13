# CARE tests and EC2 releases

[CARE CI and deployment](../.github/workflows/ci-cd.yml) checks pull requests into `main` or `issue-2-booking`, pushes to `main`, and manual runs. Pull requests only run tests. You can merge the workflow while the server configuration is pending.

## What CI verifies

The Ubuntu runner builds the app, starts a clean MySQL 8.4 database from `sql/part2_app.sql` and checks both sign-in pages. It runs the signup script directly against the disposable app, then runs pytest with database tests enabled. Signup is excluded from pytest to avoid creating the same accounts twice. The workflow removes its isolated Docker project and test volumes after the run.

The tests run against the checked-out commit. The workflow picks up `requirements-test.txt` and the integration suites when they land. Until then, a green check covers only the tests present on that branch. The deployment tests simulate the server and verify failure handling without using AWS credentials.

## Connect the existing server

1. Have the repository admin create a [GitHub environment](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) called `production`. Under deployment branches and tags, allow only the `main` branch. Configure a required reviewer if the team wants approval before each release.
2. SSH is closed to the internet. Each deployment signs in to AWS with a short-lived GitHub identity, allows SSH from the runner's own address, and removes that rule when it ends. The AWS role trusts only the `production` environment on `main` and can change only the server's security group. The script expects an existing `ec2-user` deployment in `~/care_webapp`, its server-side `.env`, both Compose files, a running Compose database, and the existing HTTPS certificate. Keep automatic deployment disabled if connectivity or authorization is missing.
3. Add the following **environment secrets** to `production`. Keep credentials out of chat, commits and workflow logs.

| Name | Value |
| --- | --- |
| `CARE_EC2_IP` | Public IPv4 address used by the current HTTPS certificate |
| `CARE_AWS_ROLE_ARN` | ARN of the `care-webapp-github-deploy` IAM role |
| `CARE_SSH_KEY` | Complete multiline private key for a dedicated deployment identity authorized by the server operator for unattended use |
| `CARE_KNOWN_HOSTS` | A known_hosts entry for that IP, verified by the operator against a trusted server fingerprint |

## First release and subsequent updates

- After the workflow reaches `main`, open **Actions → CARE CI and deployment → Run workflow**, select `main` and leave the deploy checkbox clear for a test-only run.
- To update EC2 manually, run it again on `main` with **Deploy the tested main commit to EC2** checked. Tests must pass first. Only the latest main commit can deploy. Deployment jobs run one at a time.
- After a successful manual release, set the **repository Actions variable** `CARE_AUTO_DEPLOY` to `true` to deploy passing pushes to `main`, including merges. Leave it unset or set it to `false` for manual releases only.

The script builds from the tested source on EC2. The server resolves dependencies again at build time. It updates the app and nginx, preserves the database and its volumes, and checks HTTPS `/health` and `/login`. It does not apply SQL migrations. Changes to the seed script require a separate migration plan for existing data.

If a runner dies before cleanup, the next deployment removes the leftover rule. You can also delete the port 22 rule described as `github-actions-deploy` from the security group by hand.

If a check fails after restart, review the app and nginx logs on the server. Disable automatic deployments, revert the faulty change through a reviewed PR and deploy the corrected main commit. There is no automatic rollback. The [certificate renewal unit](../deploy/care-cert-renew.service) is separate from releases. If the server uses a previously installed copy, the operator must update that copy and reload systemd to pick up unit changes.
