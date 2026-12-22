# Packet analysis: a prefix-filter mistake on the wire

Capture file: [`docs/pcap/prefix_filter_leaf1_eth1.pcap`](pcap/prefix_filter_leaf1_eth1.pcap),
BGP (tcp/179) on leaf1 eth1, the link to spine1, taken 2026-12-22 08:19 UTC
while `prefix_filter` was injected by hand and then remediated.

How it was captured (a netshoot container sharing leaf1's network namespace,
because the FRR image has no tcpdump):

```
docker run --rm --net container:clab-netlab-bgp-leaf1 -v "$PWD/docs/pcap":/pcap \
  nicolaka/netshoot:v0.13 timeout 40 tcpdump -ni eth1 -w /pcap/prefix_filter_leaf1_eth1.pcap 'tcp port 179'
netlab fault inject prefix_filter --yes        # lab clock 1797927557.306
netlab remediate --yes
```

Decoded with `tshark -r ... -Y 'bgp.type == 2' -O bgp`:

| Frame | Lab time (epoch) | Since fault | Direction | Content |
|---|---|---|---|---|
| 12 | 1797927562.378 | +5.07 s | spine1 -> leaf1 | UPDATE, **withdrawn** 10.10.2.0/24 |
| 32 | 1797927577.223 | +19.92 s | spine1 -> leaf1 | UPDATE, NLRI 10.10.2.0/24, AS_PATH `65000 65102`, NEXT_HOP 10.0.0.0 |

Every other packet in the capture is a 19-byte KEEPALIVE or an ACK, every 3 s
in each direction (the `datacenter` keepalive timer).

What it shows:

1. **The session never went down.** No NOTIFICATION, no OPEN, and keepalives
   continue throughout. Session-state monitoring alone would show green.
2. **The withdraw arrives 5.07 s after the edit.** FRR applies prefix-list
   changes to outbound policy after `bgp route-map delay-timer` (default 5 s).
   This is why `prefix_filter` detection is 5-7 s while other faults are
   detected in under 0.5 s.
3. **spine1 propagated leaf2's withdraw.** spine1 itself was never
   misconfigured: it simply stopped having the route to re-advertise.
4. **The repair restored the exact original path attributes.** AS path
   `65000 65102` and next hop 10.0.0.0 match the intent the validator
   computes for leaf1 (`netlab check-inventory`).

At the same moment the host saw:

```
$ docker exec clab-netlab-bgp-leaf1 ip route get 10.10.2.10
RTNETLINK answers: Network unreachable
$ docker exec clab-netlab-bgp-host1 ping -c3 -W1 -I eth1 10.10.2.10
3 packets transmitted, 0 received, 100% packet loss
```

leaf1 answers "Network unreachable" and does not forward toward the
management network, because the routers' Docker default route is removed at
boot.
