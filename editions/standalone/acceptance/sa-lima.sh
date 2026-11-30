#!/usr/bin/env bash
# SA-L: the acceptance SA-01 to SA-13 of the standalone delivery in fresh
# Lima VMs (Debian 12, aarch64) on a test host. Run from a checkout of the
# repository; the delivery is the committed tree of editions/standalone.
#
#   editions/standalone/acceptance/sa-lima.sh --out DIR --actor PROGRAM
#       --recipient age1... --identity FILE [--base-ref TAG]
#       [--issuer URL --issuer-admin ID --check-accounts FILE [--issuer-ca FILE]]
#
# papaia-sa1 runs SA-01 to SA-10 and SA-13 (4 vCPU, 8 GiB), papaia-sa2 the
# restore of SA-11 from the archive of SA-09 after papaia-sa1 is gone,
# papaia-sa3 way b against the foreign provider of SA-12 (2 vCPU, 4 GiB).
# The base version of SA-10 is the delivery at --base-ref (the first tagged
# state); without it SA-10 does not pass. The foreign provider, its
# throw-away realm and the check accounts there come from the test harness,
# as does the actor (sa_run.py, "--actor"). The VMs mount nothing of the
# host; after Docker is installed their way out is limited to DNS, https
# and private addresses. Every VM is deleted at the end, also after a
# failure. DIR receives one protocol per VM and protocol.json, the merged
# one: the release evidence. Exit 0 only when every step passed.
set -euo pipefail

readonly VMS="papaia-sa1 papaia-sa2 papaia-sa3"
out="" actor="" recipient="" identity="" base_ref="" issuer="" issuer_admin=""
accounts="" issuer_ca=""

fail() {
    printf 'sa-lima: %s\n' "$1" >&2
    exit 2
}

while (($#)); do
    (($# >= 2)) || fail "value for $1 is missing"
    case "$1" in
        --out) out="$2" ;;
        --actor) actor="$2" ;;
        --recipient) recipient="$2" ;;
        --identity) identity="$2" ;;
        --base-ref) base_ref="$2" ;;
        --issuer) issuer="$2" ;;
        --issuer-admin) issuer_admin="$2" ;;
        --check-accounts) accounts="$2" ;;
        --issuer-ca) issuer_ca="$2" ;;
        *) fail "unknown argument: $1" ;;
    esac
    shift 2
done
[[ -n "$out" && -x "$actor" && -f "$identity" ]] || fail "--out, --actor and --identity are required"
[[ "$recipient" =~ ^age1[a-z0-9]{50,100}$ ]] || fail "invalid --recipient"
[[ -z "$base_ref" || "$base_ref" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "invalid --base-ref"
if [[ -n "$issuer" ]]; then
    [[ "$issuer" =~ ^https://[A-Za-z0-9.:/_-]{1,250}$ ]] || fail "invalid --issuer"
    [[ "$issuer_admin" =~ ^[A-Za-z0-9-]{1,64}$ && -f "$accounts" ]] ||
        fail "--issuer needs --issuer-admin and --check-accounts"
    [[ -z "$issuer_ca" || -f "$issuer_ca" ]] || fail "--issuer-ca not found"
fi
command -v limactl >/dev/null || fail "limactl is missing"
for vm in $VMS; do
    if limactl list --quiet 2>/dev/null | grep -qx "$vm"; then fail "VM $vm exists already"; fi
done

root="$(git rev-parse --show-toplevel)"
commit="$(git -C "$root" rev-parse HEAD)"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
work="$(mktemp -d "${TMPDIR:-/tmp}/flow-sa-lima.XXXXXX")"

cleanup() {
    local vm
    for vm in $VMS; do limactl delete --force "$vm" >/dev/null 2>&1 || true; done
    rm -rf "$work"
}
trap cleanup EXIT

git -C "$root" archive --format=tar --output="$work/delivery.tar" "$commit:editions/standalone"
if [[ -n "$base_ref" ]]; then
    git -C "$root" archive --format=tar --output="$work/base.tar" "$base_ref:editions/standalone"
fi

in_vm() { # vm command...
    local vm="$1"
    shift
    limactl shell --workdir / "$vm" -- "$@"
}

machine() { # vm cpus memory-GiB
    limactl create --name="$1" --tty=false --vm-type=vz --cpus="$2" --memory="$3" \
        --mount-none template://debian-12 >/dev/null
    limactl start --tty=false "$1" >/dev/null
    # Docker Engine and Compose v2 from the packages of Docker for Debian.
    # shellcheck disable=SC2016 # expanded in the VM
    in_vm "$1" sudo sh -euc '
        apt-get update -q && apt-get install -qy ca-certificates curl nftables python3
        install -m 0755 -d /etc/apt/keyrings
        curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
        echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian bookworm stable" \
            >/etc/apt/sources.list.d/docker.list
        apt-get update -q && apt-get install -qy docker-ce docker-ce-cli containerd.io docker-compose-plugin
        nft -f - <<RULES
table inet flow_sa_egress {
    set private { type ipv4_addr; flags interval; elements = { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 } }
    chain output {
        type filter hook output priority 0; policy drop;
        oif "lo" accept
        ct state established,related accept
        ip daddr @private accept
        udp dport 53 accept
        tcp dport { 53, 443 } accept
    }
    chain forward {
        type filter hook forward priority -10; policy drop;
        ct state established,related accept
        ip daddr @private accept
        udp dport 53 accept
        tcp dport 443 accept
    }
}
RULES'
    # shellcheck disable=SC2016 # expanded in the VM
    in_vm "$1" sh -c 'sudo usermod -aG docker "$(id -un)"'
    # A new sign-in picks up the group of the runtime.
    limactl stop "$1" >/dev/null && limactl start --tty=false "$1" >/dev/null
    limactl copy "$work/delivery.tar" "$1:/tmp/delivery.tar"
    limactl copy "$actor" "$1:/tmp/actor"
    # shellcheck disable=SC2016 # expanded in the VM
    in_vm "$1" sh -euc 'mkdir -p "$HOME/flow" && tar -xf /tmp/delivery.tar -C "$HOME/flow"
        install -m 0700 /tmp/actor "$HOME/actor"'
}

address() { # vm -> its address and a host name for it in /etc/hosts
    local ip
    ip="$(in_vm "$1" hostname -I | awk '{print $1}')"
    in_vm "$1" sh -c "echo '$ip $1.test' | sudo tee -a /etc/hosts >/dev/null"
    printf '%s' "$ip"
}

home_of() { # vm
    # shellcheck disable=SC2016 # expanded in the VM
    in_vm "$1" sh -c 'printf "%s" "$HOME"'
}

run_sa() { # vm machine protocol arguments...
    local vm="$1" kind="$2" name="$3" ip home
    shift 3
    ip="$(address "$vm")"
    home="$(home_of "$vm")"
    # The protocol of a failed run is evidence as well.
    in_vm "$vm" python3 "$home/flow/acceptance/sa_run.py" "$kind" \
        --delivery "$home/flow" --out "/tmp/$name" --commit "$commit" \
        --actor "$home/actor" --host "$vm.test" --address "$ip" --allow-port 22 "$@" || true
    limactl copy "$vm:/tmp/$name" "$out/$name" || true
}

machine papaia-sa1 4 8
base_args=()
if [[ -f "$work/base.tar" ]]; then
    limactl copy "$work/base.tar" papaia-sa1:/tmp/base.tar
    # shellcheck disable=SC2016 # expanded in the VM
    in_vm papaia-sa1 sh -euc 'mkdir -p "$HOME/flow-base" && tar -xf /tmp/base.tar -C "$HOME/flow-base"'
    base_args=(--base "$(home_of papaia-sa1)/flow-base")
fi
run_sa papaia-sa1 first sa1.json --recipient "$recipient" --handoff /tmp/handoff \
    ${base_args[@]+"${base_args[@]}"}
archive="$(in_vm papaia-sa1 sh -c 'ls /tmp/handoff/flow-backup-* 2>/dev/null | grep -v "\.sha256$" | head -n 1' || true)"
if [[ -n "$archive" ]]; then
    limactl copy "papaia-sa1:$archive" "$work/"
    limactl copy "papaia-sa1:$archive.sha256" "$work/"
fi
# SA-11: the first machine is discarded before the second one restores.
limactl delete --force papaia-sa1 >/dev/null

if [[ -n "$archive" ]]; then
    machine papaia-sa2 4 8
    name="$(basename "$archive")"
    limactl copy "$work/$name" "papaia-sa2:/tmp/$name"
    limactl copy "$work/$name.sha256" "papaia-sa2:/tmp/$name.sha256"
    limactl copy "$identity" papaia-sa2:/tmp/identity
    in_vm papaia-sa2 chmod 0600 /tmp/identity
    run_sa papaia-sa2 restore sa2.json --archive "/tmp/$name" --identity /tmp/identity
    limactl delete --force papaia-sa2 >/dev/null
fi

if [[ -n "$issuer" ]]; then
    machine papaia-sa3 2 4
    # Lines user:password-file; the password files go along, the file is written anew.
    in_vm papaia-sa3 sh -c 'umask 077 && mkdir -p /tmp/check && : >/tmp/check-accounts'
    number=0
    while IFS=: read -r user secret; do
        [[ -n "$user" ]] || continue
        [[ "$user" =~ ^[a-z][a-z0-9._-]{0,62}$ && -f "$secret" ]] || fail "invalid line in --check-accounts"
        number=$((number + 1))
        limactl copy "$secret" "papaia-sa3:/tmp/check/$number"
        in_vm papaia-sa3 sh -c "chmod 0600 /tmp/check/$number && echo '$user:/tmp/check/$number' >>/tmp/check-accounts"
    done <"$accounts"
    ca_args=()
    if [[ -n "$issuer_ca" ]]; then
        limactl copy "$issuer_ca" papaia-sa3:/tmp/issuer-ca.pem
        ca_args=(--issuer-ca /tmp/issuer-ca.pem)
    fi
    run_sa papaia-sa3 external sa3.json --issuer "$issuer" --admin "$issuer_admin" \
        --check-accounts /tmp/check-accounts ${ca_args[@]+"${ca_args[@]}"}
    limactl delete --force papaia-sa3 >/dev/null
fi

protocols=()
for name in sa1.json sa2.json sa3.json; do
    if [[ -f "$out/$name" ]]; then protocols+=("$out/$name"); fi
done
((${#protocols[@]})) || fail "no protocol was written"
python3 "$root/editions/standalone/acceptance/sa_run.py" merge "${protocols[@]}" --out "$out/protocol.json"
