# Sourced by the firmware build scripts: check out MicroPython source from
# the-outhouse/micropython, the fork that holds mpexec's firmware changes as
# branches (one per fix, plus the mpexec-* integration branches boards run).
#
#   fork_checkout SRC REF
#
# SRC is a cached partial clone (created on first use). REF is a branch of the
# fork, a tag or commit in it, an upstream MicroPython tag (v1.29.0) or a
# WIZnet tag (v1.29.0-WIZnet-timeout); anything `git rev-parse` takes, so
# `wiznet-toe-sockets~1` works too. Branches are read from the fork as it is
# now, so a build always gets the latest push.
#
# FORK overrides where the fork is fetched from, for example a local clone to
# build a branch before pushing it: FORK=~/code/micropython REF=my-fix ...
#
# The checkout is forced: edits in SRC are thrown away. Make changes on a
# branch of the fork instead.

FORK="${FORK:-https://github.com/the-outhouse/micropython}"

fork_checkout() {
    local src="$1" ref="$2" commit=""
    if [ ! -d "$src/.git" ]; then
        git clone -q --filter=blob:none --no-checkout "$FORK" "$src"
        git -C "$src" remote add upstream https://github.com/micropython/micropython
        git -C "$src" remote add wiznet https://github.com/WIZnet-ioNIC/WIZnet-EVB-Pico-micropython
    fi
    git -C "$src" remote set-url origin "$FORK"
    git -C "$src" fetch -q --prune origin
    commit="$(git -C "$src" rev-parse -q --verify "origin/$ref^{commit}" \
           || git -C "$src" rev-parse -q --verify "$ref^{commit}" || true)"
    if [ -z "$commit" ]; then    # a tag the fork doesn't carry: try upstream, then WIZnet
        # --filter makes them promisor remotes, which a partial clone needs to
        # fetch from at all; --no-tags stops every other tag coming along.
        local remote
        for remote in upstream wiznet; do
            git -C "$src" fetch -q --no-tags --filter=blob:none "$remote" \
                "refs/tags/$ref:refs/tags/$ref" 2>/dev/null && break
        done
        commit="$(git -C "$src" rev-parse -q --verify "$ref^{commit}" || true)"
    fi
    if [ -z "$commit" ]; then
        echo "fork_checkout: no such ref: $ref" >&2
        return 1
    fi
    git -C "$src" checkout -q -f --detach "$commit"
    echo "Source: $ref = $(git -C "$src" log -1 --format='%h %s' "$commit")"
}

# REF as a file-name label: v1.29.0, mpexec-wiznet-v1.29, wiznet-toe-sockets-1.
ref_label() {
    printf '%s' "$1" | tr '/~^:' '----'
}
