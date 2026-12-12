# Visual X OS

Bootstrap foundation for an AWS-backed, Projects v2-driven agent factory at
`visualx.dev`. This repository began without an application. These templates
are **not a deployed full-stack application or a running agent service**.
They establish project organization, private sandbox infrastructure, repository
gates, and integration contracts; product-specific frontend/backend code and
provider runtimes still need to be supplied.

## Local bootstrap

Requires Linux and Python 3.12+, without third-party packages:

```sh
python3 /home/runner/work/visual-x-os/visual-x-os/scripts/bootstrap.py validate
python3 -m unittest discover -s /home/runner/work/visual-x-os/visual-x-os/tests -v
python3 /home/runner/work/visual-x-os/visual-x-os/scripts/bootstrap.py project \
  --client "Acme Business" --name "Web Store"
```

All generated projects belong under
`/home/runner/work/visual-x-os/visual-x-os/projects/A/acme-business/web-store/`.
Businesses are normalized to lowercase ASCII slugs, grouped by first letter
(or first digit), and sorted lexicographically when listed. Original names
remain in `project.json`. Repeating the same request is safe; conflicting
normalized names and symlinks are rejected. Generated workspaces are ignored
by Git; export approved artifacts to the private AWS bucket under the same
`projects/<initial>/<business>/<project>/` key structure. This naming scheme is
not process isolation: execute untrusted builds in separate ephemeral compute
with per-client credentials, quotas and network restrictions, not on the
bootstrap host or with the shared sandbox role.

## GitHub settings and Projects v2

Edit `/home/runner/work/visual-x-os/visual-x-os/factory.json`:

* Confirm the notification address. The supplied `eden@strategicmindsai,com`
  is invalid, so `alert_email` is intentionally unset rather than guessed.
* Set `validator_app_id` and `guardian_app_id` to distinct **numeric GitHub App
  IDs**, not installation IDs. They must be independently operated and cannot
  be GitHub Actions.
* Map the proposed builder/validator/guardian team names to the enterprise's
  actual teams before applying. No enterprise team layout was supplied.
  The bootstrap does not assign people, grant organization admin access,
  or modify other repositories.

Register the three manifests in
`/home/runner/work/visual-x-os/visual-x-os/templates/` using the
[GitHub App manifest flow](https://docs.github.com/en/apps/sharing-github-apps/registering-a-github-app-from-a-manifest)
at `https://github.com/organizations/Visual-X-Factory/settings/apps/new`.
This requires a POST with a JSON `manifest` parameter, an authenticated
organization owner, and a secure state-checked callback/code exchange; opening
the URL alone does not register the App. Store generated private keys and
webhook secrets in a secret manager, never in source. Install Apps only on
selected repositories.

Webhook URLs are reserved contracts, **not implemented endpoints**; hooks are
disabled until their authenticated handlers are deployed. Handlers must verify
GitHub webhook signatures, deduplicate deliveries, bound retries, and treat
issue/PR text and model output as untrusted data. Neither manifest grants
repository administration. The builder can write code/issues/PRs/organization
Projects v2 but cannot issue check runs. The separate validator and guardian
each issue their own App-pinned check.

With an authenticated `gh` CLI and an operator identity authorized to manage
this repository, organization teams and Projects v2:

```sh
# Preview the ruleset without changing GitHub:
python3 /home/runner/work/visual-x-os/visual-x-os/scripts/bootstrap.py github
# Explicitly apply live settings:
python3 /home/runner/work/visual-x-os/visual-x-os/scripts/bootstrap.py github --apply
```

The apply command installs protection **before** enabling auto-merge, creates
or updates only the named repository ruleset, grants configured teams access
to this repository, and creates/reuses and links the named organization
Projects v2 board. Existing unrelated rulesets are preserved and may impose
additional requirements. Multiple matching boards/rulesets fail rather than
selecting an arbitrary one. API operations are not transactional: on failure,
inspect the partial changes and rerun after resolving the cause.

On the board, enable GitHub's built-in auto-add workflow for this repository's
issues and PRs and its built-in status workflows. Linking alone does **not**
populate the board. The future factory handler should use Projects v2
`addProjectV2ItemById` and `updateProjectV2ItemFieldValue` to reconcile delivery
events with board state. These handlers are not supplied here.

### Validator and guardian operating contract

* Local `bootstrap-tests` runs the repository tests in a read-only GitHub
  Actions job, without deployment or provider credentials. It is advisory:
  PRs can modify local workflow/tests, so it cannot satisfy a required gate.
* The independent validator emits `factory-validator` from its configured App
  after testing the current head SHA in isolated compute against trusted
  validation policy. Its workflow, policy and signing key must not be writable
  by the builder. Missing or removed tests must fail validation.
* The guardian independently evaluates the **current head SHA** and emits a
  `guardian` check from its configured App. It must fail closed on missing
  tests, security findings, policy/workflow changes it cannot verify,
  unavailable providers, stale evidence, and budget authorization failures.
* The ruleset requires both checks, an up-to-date branch, resolved review
  threads, and a PR. Force pushes/deletion are blocked; bypass actors are empty.
  Human approving-review count is zero: this is machine validation, not a bot
  pretending to be a human or replacing legal/account-owner responsibilities.
* The builder may request native auto-merge using its installation identity;
  it must not merge directly, forge guardian evidence, weaken gates, or
  self-approve. The guardian's signing key/runtime must be inaccessible to
  builders and PR-controlled jobs. Keep both policies outside builder control.
  Required checks are pinned to two distinct App IDs; GitHub Actions App ID
  `15368` is explicitly rejected.
* GPT/Kiro generate candidate changes in isolated workspaces; no issue text or
  model-generated shell command is executed by a privileged control plane.
  Validators check artifacts; guardians authorize promotion; alerts go to the
  confirmed delegated operator.

Native auto-merge still obeys GitHub licensing, organization policies, actor
eligibility, and any other rulesets. Copilot-generated PRs can require external
approval under GitHub's own rules; repository templates cannot override that.
Do not remove an enforced approval to claim unattended operation. A missing
guardian service will deliberately block merging.

## AWS sandbox and alerts

The CloudFormation template at
`/home/runner/work/visual-x-os/visual-x-os/infrastructure/sandbox.json` provisions:

* Private, encrypted, versioned S3 project storage with TLS-only access.
* Encrypted DynamoDB project metadata with point-in-time recovery.
* GitHub OIDC identity scoped to **this repo's `sandbox` environment**, and
  a one-hour sandbox role limited to project object read/write and table access.
  It cannot deploy infrastructure or administer accounts.
* SNS email notifications for budget thresholds (50%, 80%, 100% actual and
  100% forecast) and DynamoDB write-throttle alarms.
* One **account-wide** USD 50 monthly AWS cost budget.

Use an authorized AWS operator identity for the initial deployment:

```sh
export ALERT_EMAIL='replace-with-confirmed-address'
aws cloudformation validate-template \
  --template-body file:///home/runner/work/visual-x-os/visual-x-os/infrastructure/sandbox.json
aws cloudformation deploy \
  --template-file /home/runner/work/visual-x-os/visual-x-os/infrastructure/sandbox.json \
  --stack-name visual-x-sandbox --capabilities CAPABILITY_IAM \
  --parameter-overrides "AlertEmail=$ALERT_EMAIL"
aws cloudformation describe-stacks --stack-name visual-x-sandbox \
  --query 'Stacks[0].Outputs'
```

If the account already has the GitHub OIDC provider, pass
`ExistingOidcProviderArn=arn:aws:iam::<account-id>:oidc-provider/token.actions.githubusercontent.com`
as another parameter override. Deploy a single budget stack per AWS account;
multiple stacks do not create a shared cross-provider budget.

Create the GitHub `sandbox` environment and restrict deployment branches to
the protected default branch before using this role. OIDC's environment
subject does not itself enforce a branch restriction. Configure the role ARN
from stack outputs in trusted workflows; do not expose it to PR workflows or
enable deployment from arbitrary branches. Initial provisioning/installations,
SNS subscription confirmation and domain ownership require account-owner
authorization, even when routine PR merging uses no human review.

Confirm the SNS email subscription and test delivery before relying on alerts.
The stack covers its budget/throttle alarms, **not all GitHub or provider
alerts**. Connect workflow failures, guardian failures, provider errors and
security alerts to a signature-verified notification adapter publishing to
the stack's SNS topic; the sandbox role intentionally cannot publish alerts.
Subscribe the confirmed delegated operator through the actual organization
notification/incident settings as well. No admin access is inferred or granted
from an email address.

S3/table data is retained on stack deletion; clean it up deliberately to avoid
ongoing costs. This template does not serve `visualx.dev`, create DNS records,
provision certificates, deploy arbitrary client apps, or establish a compute
security boundary. Supply the domain's hosted-zone/account details and the
frontend/backend deployment requirements before adding those resources.

## Providers, spending and activation checklist

`factory.json` records GPT, Kiro, Radar and Eitherverse as **disabled integration
slots**, not functioning adapters. Supply authenticated APIs, installation IDs,
enterprise guidance/template repository references, model selection and access
policies before enabling any runtime. Do not invent Radar/Eitherverse endpoints
or grant agents enterprise-wide access.

Kiro has its own [GitHub integration](https://kiro.dev/docs/web/github/);
install its vendor App and confirm account/organization availability. Choose
whether “GPT” means a direct OpenAI API or a GitHub-hosted model; credentials,
data handling and billing are different. Vendor subscriptions and secrets
cannot be bootstrapped by a repository commit.

**USD 50 is a target, not an enforced global ceiling.** AWS Budgets is delayed
notification, not a hard cap; retained data and subscriptions keep accruing
charges. Configure GitHub's supported stop-usage budgets for metered products
and provider-specific quotas separately. Direct GPT/Kiro subscriptions may
have different limits. A total $50 across AWS/GitHub/GPT/Kiro requires a
shared accounting/admission service that reserves cost before starting work,
fails closed when costs are unknown, and reconciles actual charges; it is not
implemented here. Do not authorize production spending based on this template.

Before calling the system operational:

1. Confirm alert email, enterprise teams, delegated identities and budget scope.
2. Register/install Apps and deploy independent validator/guardian and factory handlers.
3. Apply GitHub settings; activate Projects v2 auto-add/status workflows.
4. Deploy AWS, confirm SNS, restrict sandbox environment branches, exercise OIDC.
5. Implement isolated builds, GPT/Kiro adapters and vetted Radar/Eitherverse input.
6. Configure DNS/TLS and the specified application stack for `visualx.dev`.
7. Verify a test issue becomes a board item, a PR fails without its guardian,
   an authorized passing PR auto-merges, sandbox artifacts land under the
   correct client prefix, alerts arrive, and denied spending prevents new work.

Local tests cover policy/CLI invariants only. Live GitHub/AWS behavior and
vendor billing have not been validated by these offline tests.
