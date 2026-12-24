#!/usr/bin/env bash
# Creates a small made-up project to try ChangePulse on, in a new folder:
#
#   examples/demo/create.sh FOLDER
#
#   FOLDER/shop      a git repository with nine commits by two invented people
#   FOLDER/env.sh    keeps ChangePulse's settings and reports for the demo in FOLDER too
#
# Nothing outside FOLDER is read or changed. Delete FOLDER to remove everything.
set -euo pipefail

if [ $# -ne 1 ]; then
    echo "usage: $0 FOLDER" >&2
    exit 2
fi
if [ -e "$1" ]; then
    echo "$1 already exists; choose a new folder" >&2
    exit 1
fi
mkdir -p "$1"
root=$(cd "$1" && pwd)

# Your own git settings, hooks and signing keys are not used. Git before 2.32 does not know
# GIT_CONFIG_GLOBAL, so it also gets a home folder without settings.
unset "${!GIT_@}"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 HOME=$root XDG_CONFIG_HOME=$root/none

git init -q "$root/shop"
cd "$root/shop"
git symbolic-ref HEAD refs/heads/main

# commit WHEN AUTHOR FILE MESSAGE
commit() {
    local when
    when=$(date -d "$1" +"%Y-%m-%dT%H:%M:%S%z")
    mkdir -p "$(dirname "$3")"
    echo "$4" | head -n 1 >>"$3"
    git add -A
    GIT_AUTHOR_NAME=$2 GIT_AUTHOR_EMAIL=demo@example.invalid GIT_AUTHOR_DATE=$when \
        GIT_COMMITTER_NAME=$2 GIT_COMMITTER_EMAIL=demo@example.invalid GIT_COMMITTER_DATE=$when \
        git commit -q -m "$4"
}

commit "3 days ago 10:00" "Maya Rao" README.md "chore: start the shop"
git tag v1.0
commit "2 days ago 11:00" "Maya Rao" src/cart/coupons.py "feat(cart): add coupon codes at checkout

Shoppers can enter one coupon code per order."
commit "2 days ago 15:00" "Sam Cole" src/cart/totals.py "fix(cart): round totals to two decimals

Totals could be off by one cent."
commit "yesterday 09:30" "Sam Cole" src/search/index.py "perf(search): cache the product index"
commit "yesterday 14:00" "Maya Rao" src/api/orders.py "feat(api)!: require a token for /orders

BREAKING CHANGE: partners must send an access token with every request."
commit "yesterday 16:00" "Maya Rao" src/legacy.py "chore: remove unused settings"
commit "now" "Maya Rao" src/login/form.html "fix(login): show an error for a wrong password"
commit "now" "Sam Cole" src/login/text.html "Update login text"
commit "now" "Maya Rao" src/login/reset.py "feat(login): add a password reset page"
git tag v1.1

cat >"$root/env.sh" <<EOF
export XDG_CONFIG_HOME=$(printf %q "$root/settings")
export XDG_DATA_HOME=$(printf %q "$root/data")
EOF

echo "Created $root/shop"
echo
echo "To try ChangePulse on it, run:"
echo "  source $(printf %q "$root/env.sh")"
echo "  cd $(printf %q "$root/shop")"
echo "  changepulse init --author \"Maya Rao\""
echo "  changepulse daily"
