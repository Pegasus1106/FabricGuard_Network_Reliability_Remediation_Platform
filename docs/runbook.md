# Operations runbook: validation, remediation, rollback

All commands run from the repository root with the virtualenv
(`.venv/bin/python -m netlab ...`, shortened to `netlab` below). Every
command writes a timestamped JSON record under `results/runs/`.

## Daily checks

| Question | Command |
|---|---|
| Is the inventory valid, and what does it imply? | `netlab check-inventory` |
| Are generated files current? | `netlab generate --check` |
| Does the lab match intent? | `netlab validate` (exit code 1 if anything fails; `--problems` prints only failures) |
| Has anything drifted? | `netlab drift`: generated files, running config (via `frr-reload.py --test`), observed state |
| What is wrong? | `netlab diagnose` |
| Why is this route here? | `netlab explain-route leaf1 10.10.2.0/24` |

## Applying intended configuration

```
netlab generate            # render from inventory (no-op if unchanged)
netlab apply --dry-run     # show per-router diff, change nothing
netlab apply               # prompts for approval; --yes for non-interactive use
```

`apply` refuses to run if the generated files are stale. Before changing a
router it saves the running config to `results/backups/<timestamp>/<node>.conf`,
applies the change with `frr-reload.py --reload`, then checks that the
running config and the intent now match. A second `apply` reports "nothing to
apply" (tested in `test_apply_twice_changes_nothing`).

## Remediation

```
netlab remediate --dry-run     # plan only
netlab remediate               # plan, ask for approval, act, validate
netlab remediate --yes --max-attempts 3 --settle-timeout 30
```

The engine maps failing checks to a fixed set of actions:

| Failing evidence | Action | Command executed |
|---|---|---|
| `daemon:<node>:<d>` reports stopped | `restart_daemon` | `/usr/lib/frr/watchfrr.sh start <d>` (also reloads that daemon's config) |
| `interface:<node>:<if>` with `admin=down` | `restore_interface` | `ip link set <if> up` |
| running config differs from `/etc/frr/frr.conf` | `restore_config` | backup, then `frr-reload.py --reload /etc/frr/frr.conf` |
| host default route wrong | `restore_host` | `ip route replace default via <gw> dev eth1` |

What it deliberately does **not** do:

- It does not act on missing evidence. A node that cannot be reached is
  reported, not "fixed".
- It does not touch the far end of a down link. If spine1:eth1 is down only
  because leaf1:eth1 is disabled, only leaf1 is acted on.
- It has no action for data-plane degradation with a healthy control plane
  (netem), or for a stopped collector. It reports `no_action` and lists the
  failing checks.
- It does not diff the config of a router whose routing daemon is down. The
  daemon is restarted first, and the next attempt re-plans.

Each attempt is collect -> plan -> approve -> act -> wait up to
`--settle-timeout` for all checks to pass. After `--max-attempts` failed
attempts it stops, records `failed` with the still-failing checks, and leaves
the lab as-is for investigation. When nothing is wrong, the plan is empty and
the outcome is `healthy` with no changes.

## Rollback

Every `restore_config` and `apply` saves the previous running config first.
To return a router to a saved config:

```
ls results/backups/                       # find the backup
netlab rollback --node leaf2 --backup results/backups/<ts>/leaf2.conf
netlab validate && netlab drift
```

`rollback` shows the file, asks for approval, copies it into the container
and loads it with `frr-reload.py --reload`. That makes the running config equal
to the backup. Drift will then report differences from intent. That is
expected: the rollback is a deliberate departure from intent until the
inventory is fixed.

To return to intent after a rollback, run `netlab apply` (or `netlab remediate`).

If FRR itself is wedged on a node:

```
docker exec clab-netlab-bgp-<node> /usr/lib/frr/watchfrr.sh restart all
```

Last resort, rebuild the lab from the inventory (loses nothing that is not
in the inventory):

```
make destroy deploy
```

## Injecting faults by hand

```
netlab fault inject link_down        # prompts; --yes to skip
netlab diagnose
netlab remediate --dry-run
netlab remediate
netlab fault clear link_down         # harness clear, if remediation was not used
```

Scenarios: `link_down`, `daemon_stop`, `prefix_filter`, `netem`,
`collector_stop` (BGP lab), `ospf_link_down` (OSPF lab).

## Packet-level investigation

The hosts use the netshoot image (tcpdump, traceroute, iperf3):

```
docker exec clab-netlab-bgp-host1 traceroute -n 10.10.2.10
docker exec clab-netlab-bgp-host1 tcpdump -ni eth1 -c 20 icmp     # the FRR image has no tcpdump
# capture on a router link from a netshoot container sharing the router's netns:
docker run --rm --net container:clab-netlab-bgp-leaf1 nicolaka/netshoot:v0.13 tcpdump -ni eth1 -c 20 'tcp port 179 or icmp'
docker exec clab-netlab-bgp-leaf1 tc -s qdisc show
docker exec clab-netlab-bgp-leaf1 vtysh -c 'show bgp ipv4 unicast neighbors 10.0.0.0 advertised-routes'
docker exec clab-netlab-bgp-leaf1 cat /tmp/frr.log
```
