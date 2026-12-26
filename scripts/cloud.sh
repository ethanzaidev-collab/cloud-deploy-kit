#!/bin/sh
# Everything that touches the cloud account, one step at a time. Each step that creates or removes
# something first shows what, and asks. docs/RUNBOOK.md explains the order and the cost.
#
#   check       who am I, and are the settings complete?         free
#   bootstrap   state bucket, key, image registry, release role  about 1 USD a month
#   images      build, scan and push the first images            a few cents a month
#   site        the site itself                                  about 62 USD a month
#   key         store the model provider's key (asks for it)     0.40 USD a month, included above
#   status      what runs, the switch, and what was spent        free
#   pause TEXT  switch the demo off within seconds               free
#   resume      switch it on again                               free
#   destroy     remove everything, then prove that nothing is left
#   leftovers   only the proof                                   free
#
# Settings come from deploy/cloud.env, which is not in the repository. Credentials come from the
# environment or from your AWS profile, and are never written anywhere by this script.
set -eu
cd "$(dirname "$0")/.."
root=$PWD
PATH="$root/.tools/bin:$PATH"
name=cloud-deploy-kit
settings=deploy/cloud.env

say() { printf '%s\n' "$*"; }
stop() { say "$*" >&2; exit 1; }
sure() {
  printf '%s\nType "yes" to go on: ' "$1"
  read -r answer
  [ "$answer" = yes ] || stop "Nothing was done."
}
need() {
  for variable in "$@"; do
    eval "value=\${$variable:-}"
    [ -n "$value" ] || stop "Set $variable in $settings (see deploy/cloud.env.example)."
  done
}
output() { (cd infra/aws/bootstrap && tofu output -raw "$1"); }
site_output() { (cd infra/aws/site && tofu output -raw "$1"); }

[ "${1:-help}" = help ] && { sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0; }
command -v aws > /dev/null || stop "The aws command is missing: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
command -v tofu > /dev/null || stop "OpenTofu is missing: run make tools"
[ -f "$settings" ] || stop "Copy deploy/cloud.env.example to $settings and fill it in."
set -a
# shellcheck disable=SC1090
. "./$settings"
set +a
need AWS_REGION EXPECTED_ACCOUNT GITHUB_OWNER_ID GITHUB_REPOSITORY_ID ALERT_EMAIL
account=$(aws sts get-caller-identity --query Account --output text) || stop "Not signed in to AWS."
[ "$account" = "$EXPECTED_ACCOUNT" ] || stop "Signed in to account $account, but $settings expects $EXPECTED_ACCOUNT."

export TF_VAR_region="$AWS_REGION" TF_VAR_github_owner_id="$GITHUB_OWNER_ID" TF_VAR_github_repository_id="$GITHUB_REPOSITORY_ID"
export TF_VAR_alert_email="$ALERT_EMAIL" TF_VAR_use_model="${USE_MODEL:-false}" TF_VAR_model="${MODEL:-claude-sonnet-5-6}"
export TF_VAR_daily_limit_usd="${DAILY_LIMIT_USD:-1}" TF_VAR_monthly_limit_usd="${MONTHLY_LIMIT_USD:-10}"
export TF_VAR_visitor_percent="${VISITOR_PERCENT:-20}"

bootstrap_init() {
  [ -n "${TF_VAR_state_passphrase:-}" ] || stop "Set TF_VAR_state_passphrase in your shell, from your password manager."
  (cd infra/aws/bootstrap && tofu init -input=false > /dev/null)
}
site_init() {
  bootstrap_init
  TF_VAR_state_key=$(output state_key) TF_VAR_registry=$(output registry)
  # The first images keep their tag here; later releases do not go through this script.
  TF_VAR_image_tag=$(cat infra/aws/site/.first-image 2> /dev/null || git rev-parse HEAD)
  export TF_VAR_state_key TF_VAR_registry TF_VAR_image_tag
  (cd infra/aws/site && tofu init -input=false -reconfigure -backend-config="bucket=$(output state_bucket)" -backend-config="region=$AWS_REGION" > /dev/null)
}
apply() {
  (cd "infra/aws/$1" && tofu plan -input=false -out=.plan)
  sure "$2"
  (cd "infra/aws/$1" && tofu apply -input=false .plan; rm -f .plan)
}
ledger_item() { printf '{"pk":{"S":"control#site"}%s}' "$1"; }

case "$1" in
  check)
    say "account $account, region $AWS_REGION, signed in as $(aws sts get-caller-identity --query Arn --output text)"
    say "releases are accepted from repository $GITHUB_OWNER_ID/$GITHUB_REPOSITORY_ID"
    ;;
  bootstrap)
    bootstrap_init
    apply bootstrap "This creates the state bucket, a KMS key (1 USD a month), the image registry and the release role."
    if [ ! -f infra/aws/bootstrap/backend.tf ]; then
      bucket=$(output state_bucket)
      printf 'terraform {\n  backend "s3" {\n    bucket       = "%s"\n    key          = "bootstrap.tfstate"\n    region       = "%s"\n    use_lockfile = true\n  }\n}\n' "$bucket" "$AWS_REGION" > infra/aws/bootstrap/backend.tf
      (cd infra/aws/bootstrap && tofu init -input=false -migrate-state -force-copy && rm -f terraform.tfstate terraform.tfstate.backup)
    fi
    say "Set these variables of the GitHub repository (Settings, Actions, Variables). None is a secret:"
    say "  AWS_RELEASE_ROLE = $(output release_role)"
    say "  AWS_REGION       = $AWS_REGION"
    say "  REGISTRY         = $(output registry)"
    ;;
  images)
    [ -z "$(git status --porcelain)" ] || stop "Commit first: an image is named after its commit."
    bootstrap_init
    tag=$(git rev-parse HEAD) registry=$(output registry)
    make build scan
    sure "This pushes four images to your private registry."
    aws ecr get-login-password | docker login --username AWS --password-stdin "$registry"
    for part in app edge archive gate; do
      docker tag "$name-$part:local" "$registry/$name/$part:$tag"
      docker push -q "$registry/$name/$part:$tag"
    done
    docker logout "$registry"
    printf '%s' "$tag" > infra/aws/site/.first-image
    ;;
  site)
    [ -f infra/aws/site/.first-image ] || stop "Run the step \"images\" first."
    site_init
    apply site "This creates or changes the site, open to everybody. The whole of it costs about 62 USD a month until \"destroy\"."
    url=$(site_output url)
    say "Bringing the running tasks up to date with these settings:"
    REGISTRY=$TF_VAR_registry SITE_URL=$url .venv/bin/python deploy/release.py --keep-images
    say "The site: $url"
    say "Set the variable SITE_URL of the GitHub repository to it, and confirm the message AWS sent to $ALERT_EMAIL."
    ;;
  key)
    site_init
    printf 'Paste the key (it is not shown): '
    if [ -t 0 ]; then
      trap 'stty echo' EXIT INT TERM
      stty -echo
    fi
    read -r key || true
    say
    [ -n "$key" ] || stop "Nothing was entered, nothing was stored."
    # Passed on standard input, so that it is in no command line, no file and no history.
    printf '%s' "$key" | aws secretsmanager put-secret-value --secret-id "$(site_output model_key_secret)" --secret-string file:///dev/stdin > /dev/null
    unset key
    say "Stored. Set USE_MODEL=true in $settings and run the step \"site\" to use it."
    ;;
  status)
    site_init
    aws ecs describe-services --cluster "$name" --services "$name-web" "$name-gate" \
      --query 'services[].{service:serviceName,running:runningCount,wanted:desiredCount,release:deployments[0].rolloutState}' --output table
    table=$(site_output ledger_table)
    for key in "control#site" "day#$(date -u +%Y-%m-%d)" "month#$(date -u +%Y-%m)"; do
      aws dynamodb get-item --table-name "$table" --key "{\"pk\":{\"S\":\"$key\"}}" --consistent-read --output json --query Item
    done
    say "Amounts are in billionths of a dollar. The site: $(site_output url)"
    ;;
  pause)
    shift
    site_init
    note=$(printf '%s' "${*:-no reason given}" | tr -d '"\\')
    aws dynamodb put-item --table-name "$(site_output ledger_table)" --item "$(ledger_item ",\"paused\":{\"BOOL\":true},\"note\":{\"S\":\"$note\"}")"
    say "Switched off. No question is answered and no model call is made from now on; the page follows within seconds."
    ;;
  resume)
    site_init
    aws dynamodb delete-item --table-name "$(site_output ledger_table)" --key "$(ledger_item "")"
    say "Switched on."
    ;;
  destroy)
    site_init
    (cd infra/aws/site && tofu plan -destroy -input=false -out=.plan)
    sure "This removes the site, its ledger and its archive. They cannot be brought back."
    (cd infra/aws/site && tofu apply -input=false .plan; rm -f .plan .first-image)
    sure "Now the registry, the release role, and the state bucket and key."
    rm -f infra/aws/bootstrap/backend.tf
    (cd infra/aws/bootstrap && tofu init -input=false -migrate-state -force-copy && tofu destroy -input=false -auto-approve && rm -f terraform.tfstate terraform.tfstate.backup)
    exec sh "$0" leftovers
    ;;
  leftovers)
    .venv/bin/python scripts/leftovers.py --region "$AWS_REGION"
    ;;
  *) stop "Unknown step: $1 (try: sh scripts/cloud.sh help)" ;;
esac
