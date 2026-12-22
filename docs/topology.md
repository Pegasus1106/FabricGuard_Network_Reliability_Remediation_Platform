# Topologies and addressing plan

Both labs are generated from YAML inventories (`inventory/*.yml`). The tables
below restate the inventory; if they ever disagree, the inventory wins and
`python -m netlab check-inventory` prints the derived intent.

## Main topology: BGP leaf-spine (`inventory/bgp.yml`)

```mermaid
flowchart TD
    S1["spine1<br/>AS 65000<br/>lo 10.255.0.1"] ---|"10.0.0.0/31<br/>eth1 - eth1"| L1["leaf1<br/>AS 65101<br/>lo 10.255.1.1"]
    S1 ---|"10.0.0.2/31<br/>eth2 - eth1"| L2["leaf2<br/>AS 65102<br/>lo 10.255.1.2"]
    S2["spine2<br/>AS 65000<br/>lo 10.255.0.2"] ---|"10.0.0.4/31<br/>eth1 - eth2"| L1
    S2 ---|"10.0.0.6/31<br/>eth2 - eth2"| L2
    L1 ---|"10.10.1.0/24<br/>eth3 - eth1"| H1["host1<br/>10.10.1.10"]
    L2 ---|"10.10.2.0/24<br/>eth3 - eth1"| H2["host2<br/>10.10.2.10"]
```

### Addressing

| Link / interface | Subnet | A side | B side |
|---|---|---|---|
| spine1 eth1 - leaf1 eth1 | 10.0.0.0/31 | spine1 10.0.0.0 | leaf1 10.0.0.1 |
| spine1 eth2 - leaf2 eth1 | 10.0.0.2/31 | spine1 10.0.0.2 | leaf2 10.0.0.3 |
| spine2 eth1 - leaf1 eth2 | 10.0.0.4/31 | spine2 10.0.0.4 | leaf1 10.0.0.5 |
| spine2 eth2 - leaf2 eth2 | 10.0.0.6/31 | spine2 10.0.0.6 | leaf2 10.0.0.7 |
| leaf1 eth3 - host1 eth1 | 10.10.1.0/24 | leaf1 10.10.1.1 (gateway) | host1 10.10.1.10 |
| leaf2 eth3 - host2 eth1 | 10.10.2.0/24 | leaf2 10.10.2.1 (gateway) | host2 10.10.2.10 |
| Loopbacks / router IDs | 10.255.0.0/16 | spines 10.255.0.1-2 | leaves 10.255.1.1-2 |
| Management (eth0, containerlab) | 172.30.30.0/24 | docker bridge `netlab-bgp-mgmt` | |

Router-to-router links use /31s (RFC 3021): two usable addresses, no network
or broadcast address to waste.

### Sessions and policy

Four eBGP sessions (eight session ends): each leaf peers with each spine over
the directly connected /31. Both spines share AS 65000, each leaf has its own
private ASN.

| Router | Export (route-map `RM-OUT`) | Import |
|---|---|---|
| Spines | everything they accepted | per-peer `PL-FROM-<LEAF>`: only the prefixes that leaf is allowed to originate |
| Leaves | `PL-ORIGINATED`: only their own host /24 and loopback | `PL-IMPORT`: `10.10.0.0/16 le 24`, `10.255.0.0/16 le 32` |

FRR's `bgp ebgp-requires-policy` is on by default, so a session without both
route-maps would come up but exchange nothing. Every neighbor gets an inbound
and an outbound route-map for that reason.

### Route selection, explained with the lab's own state

`python -m netlab explain-route leaf1 10.10.2.0/24` prints intent, the BGP RIB
and the kernel FIB side by side. What it shows and why:

- **AS path.** leaf1 receives `10.10.2.0/24` from spine1 and spine2, both with
  AS path `65000 65102`. Same length, same neighbor AS, so both are eligible
  for multipath.
- **Next hop.** eBGP sets the next hop to the sending spine's /31 address
  (10.0.0.0 and 10.0.0.4). Both are connected, so both resolve.
- **Route installation.** `maximum-paths 2` lets zebra install both as one
  ECMP route: `10.10.2.0/24 nhid ... via 10.0.0.0 dev eth1 / via 10.0.0.4 dev eth2`.
  The kernel hashes each flow onto one of them. Before each experiment trial
  the runner records which next hop each probe flow uses (`paths_before`).
- **Loop prevention.** spine1 never learns spine2's loopback: the only path
  would be `65101 65000`, which contains spine1's own AS. The intent simulator
  (`netlab/intent.py`) applies the same rule, so validation expects it.
- **Prefix filtering.** Leaves export only `PL-ORIGINATED`, so a leaf can never
  become transit between the spines. Spines accept from each leaf only that
  leaf's prefixes, so a leaf that leaks something else is ignored.

Expected state derived from the inventory (`check-inventory` output):

| Router | Prefix | AS path | Next hops |
|---|---|---|---|
| leaf1 | 10.10.2.0/24, 10.255.1.2/32 | 65000 65102 | 2 (spine1, spine2) |
| leaf1 | 10.255.0.1/32 / 10.255.0.2/32 | 65000 | 1 (that spine) |
| leaf2 | 10.10.1.0/24, 10.255.1.1/32 | 65000 65101 | 2 |
| spines | each leaf's /24 and loopback | 65101 or 65102 | 1 |

### Management separation

- Management access is `docker exec` over the container runtime. It never
  uses the lab links.
- Hosts get `default via <leaf> dev eth1`. Probes also use `ping -I eth1`.
- Routers have the Docker-provided default route via eth0 removed at boot
  (`frr-start.sh`). Without this, a router missing a data-plane route would
  quietly send traffic to the management bridge.
- `tests/integration/test_lab.py::test_management_down_does_not_affect_data_plane`
  disables host1's eth0 and shows that the data-plane probe still passes.

## Learning topology: OSPF ring (`inventory/ospf.yml`)

```mermaid
flowchart LR
    R1["r1<br/>10.255.10.1"] ---|"10.1.0.0/31<br/>eth1 - eth2"| R2["r2<br/>10.255.10.2"]
    R2 ---|"10.1.0.2/31<br/>eth1 - eth2"| R3["r3<br/>10.255.10.3"]
    R3 ---|"10.1.0.4/31<br/>eth1 - eth2"| R1
    R1 --- PC1["pc1 10.20.1.10/24"]
    R2 --- PC2["pc2 10.20.2.10/24"]
    R3 --- PC3["pc3 10.20.3.10/24"]
```

Reference: the containerlab [frr01](https://containerlab.dev/lab-examples/frr01/)
example (three FRR routers in a ring with OSPF). Changes made here:

| Change | Reason |
|---|---|
| /31 point-to-point links, `ip ospf network point-to-point` | no DR/BDR election on two-router segments, adjacencies go straight to Full |
| hello 1 s / dead 4 s | faster, observable failure detection in the lab (defaults are 10/40) |
| host-facing interfaces and loopbacks `ip ospf passive` | advertise the networks without sending hellos to hosts |
| generated from YAML, validated against computed shortest paths | same tooling as the BGP lab |
| watchfrr not used | see methodology |

### Neighbor states

`show ip ospf neighbor` on r1 shows `Full/-` for r2 and r3. On a
point-to-point network there is no DR, hence the `-`. The states pass through
Down -> Init (hello received) -> 2-Way (own router ID seen in the peer's hello)
-> ExStart/Exchange (DBD exchange) -> Loading (LSR/LSU) -> Full (LSDBs
synchronised). With dead-interval 4 s, a silent neighbor is declared Down 4 s
after its last hello; an interface that goes down is noticed immediately.

### Route selection and the failover demo

All interfaces have the same cost (10), so r1 reaches pc2's network directly
via r2 with metric 20 (10 to r2, 10 for r2's stub). Disabling r1 eth1:

```
before:  10.20.2.0/24 metric 20 via 10.1.0.1 eth1    (r1 -> r2)
after:   10.20.2.0/24 metric 30 via 10.1.0.4 eth2    (r1 -> r3 -> r2)
```

Restoring the link brings the adjacency back to Full and the metric-20 route
returns. The opposite transit link (10.1.0.2/31 seen from r1) is reachable at
equal cost both ways, so FRR installs it with two next hops, and the validator
expects that.

Run it yourself: `make ospf-deploy`, then `pytest tests/integration -k ospf`
or the `ospf_link_down` experiment.
