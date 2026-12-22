"""Render router configs and the containerlab topology from an inventory.

Rendering is deterministic: the same inventory always produces byte-identical
files, which is what makes the generated-file drift check meaningful.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .inventory import Inventory, PrefixRange, Router

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
LABS = ROOT / "labs"


def _env() -> Environment:
    return Environment(loader=FileSystemLoader(str(TEMPLATES)), undefined=StrictUndefined,
                       trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)


def lab_dir(inv: Inventory) -> Path:
    return LABS / inv.short_name


def prefix_list_name(kind: str, peer: str | None = None) -> str:
    return f"PL-{kind}" + (f"-{peer.upper()}" if peer else "")


def _descriptions(inv: Inventory, r: Router) -> dict[str, str]:
    out = {}
    for link in inv.links_of(r.name):
        mine, other = link.end(r.name), link.other(r.name)
        out[mine.interface] = f"to {other.node}:{other.interface}"
    return out


def bgp_policy(inv: Inventory, r: Router) -> tuple[list[dict], list[dict], list[dict]]:
    """Return (prefix_lists, route_maps, neighbors) for the BGP template."""
    pls: list[dict] = []
    rms: list[dict] = []
    neighbors: list[dict] = []

    # Export policy
    if r.bgp.export == "originated":
        pls.append({"name": prefix_list_name("ORIGINATED"),
                    "entries": [{"seq": 10 * (i + 1), "action": "permit", "prefix": str(p), "ge": None, "le": None}
                                for i, p in enumerate(r.bgp.advertise)]})
        rms.append({"name": "RM-OUT", "prefix_list": prefix_list_name("ORIGINATED")})
    else:
        rms.append({"name": "RM-OUT", "prefix_list": None})  # permit all accepted routes

    # Import policy
    if r.bgp.import_policy != "peer-originated":
        entries = []
        for i, rng in enumerate(r.bgp.import_policy):
            assert isinstance(rng, PrefixRange)
            entries.append({"seq": 10 * (i + 1), "action": "permit", "prefix": str(rng.prefix),
                            "ge": rng.ge, "le": rng.le})
        pls.append({"name": prefix_list_name("IMPORT"), "entries": entries})
        rms.append({"name": "RM-IN", "prefix_list": prefix_list_name("IMPORT")})

    for peer in r.bgp.neighbors:
        link = inv.link_between(r.name, peer)
        p = inv.routers[peer]
        if r.bgp.import_policy == "peer-originated":
            pl = prefix_list_name("FROM", peer)
            pls.append({"name": pl, "entries": [{"seq": 10 * (i + 1), "action": "permit", "prefix": str(x),
                                                 "ge": None, "le": None} for i, x in enumerate(p.bgp.advertise)]})
            rm_in = f"RM-IN-{peer.upper()}"
            rms.append({"name": rm_in, "prefix_list": pl})
        else:
            rm_in = "RM-IN"
        neighbors.append({"name": peer, "ip": str(link.other(r.name).ip.ip), "asn": p.bgp.asn,
                          "rm_in": rm_in, "rm_out": "RM-OUT"})
    return pls, rms, neighbors


def render_router(inv: Inventory, r: Router) -> str:
    env = _env()
    interfaces = sorted(r.interfaces.items())
    descriptions = _descriptions(inv, r)
    if inv.protocol == "bgp":
        pls, rms, neighbors = bgp_policy(inv, r)
        return env.get_template("frr_bgp.conf.j2").render(
            r=r, interfaces=interfaces, descriptions=descriptions, prefix_lists=pls, route_maps=rms,
            neighbors=neighbors, keepalive=inv.timers.get("bgp_keepalive", 3),
            holdtime=inv.timers.get("bgp_holdtime", 9), connect_retry=inv.timers.get("bgp_connect_retry", 5))
    return env.get_template("frr_ospf.conf.j2").render(
        r=r, interfaces=interfaces, descriptions=descriptions,
        hello=inv.timers.get("ospf_hello", 10), dead=inv.timers.get("ospf_dead", 40))


def render_all(inv: Inventory) -> dict[str, str]:
    """Return {relative_path: content} for every generated file of a lab."""
    env = _env()
    files: dict[str, str] = {}
    for name, r in sorted(inv.routers.items()):
        files[f"configs/{name}/frr.conf"] = render_router(inv, r)
        files[f"configs/{name}/daemons"] = env.get_template("daemons.j2").render(protocol=inv.protocol)
        files[f"configs/{name}/vtysh.conf"] = "service integrated-vtysh-config\n"
    files["frr-start.sh"] = env.get_template("frr-start.sh.j2").render()
    try:
        inv_rel = os.path.relpath(inv.path, ROOT)
    except ValueError:
        inv_rel = str(inv.path)
    files["topology.clab.yml"] = env.get_template("topology.clab.yml.j2").render(
        inv=inv, routers=sorted(inv.routers.items()), hosts=sorted(inv.hosts.items()),
        inventory_path=inv_rel, digest=inv.digest)
    return files


@dataclass
class WriteResult:
    path: Path
    changed: bool


def write_lab(inv: Inventory, out_dir: Path | None = None) -> list[WriteResult]:
    """Write generated files. Unchanged files are not rewritten (idempotent)."""
    out_dir = out_dir or lab_dir(inv)
    results = []
    for rel, content in render_all(inv).items():
        path = out_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        changed = not path.exists() or path.read_text() != content
        if changed:
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(content)
            os.replace(tmp, path)
        if rel.endswith(".sh"):
            path.chmod(0o755)
        results.append(WriteResult(path, changed))
    return results


def file_drift(inv: Inventory, out_dir: Path | None = None) -> list[dict]:
    """Compare files on disk with a fresh render. Detects hand edits."""
    out_dir = out_dir or lab_dir(inv)
    drift = []
    for rel, content in render_all(inv).items():
        path = out_dir / rel
        if not path.exists():
            drift.append({"file": rel, "problem": "missing"})
        elif path.read_text() != content:
            drift.append({"file": rel, "problem": "differs from inventory render"})
    return drift
