# Charmhub revisions

Use these to find what is published and whether a revision contains a fix.

## Channel map

Releases are per base and architecture. `juju info` collapses them, so read
the channel map directly:

```bash
curl -s "https://api.charmhub.io/v2/charms/info/CHARM?fields=channel-map.revision.revision,channel-map.channel" \
  | jq -c '.["channel-map"][] | {channel: .channel.name, track: .channel.track,
      base: .channel.base.channel, arch: .channel.base.architecture,
      revision: .revision.revision}'
```

A newer revision on one base does not replace an older revision on another
base or track.

## Inspecting a revision

Download the published archive and inspect the code that actually shipped,
rather than the charm's latest source:

```bash
url=$(curl -s -X POST https://api.charmhub.io/v2/charms/refresh \
  -H 'Content-Type: application/json' \
  -d '{"context": [], "fields": ["download"], "actions": [{"action": "download",
       "instance-key": "triage", "name": "CHARM", "revision": REVISION}]}' \
  | jq -r '.results[0].charm.download.url')
curl -sL -o /tmp/CHARM-REVISION.charm "$url"
python3 -m zipfile -l /tmp/CHARM-REVISION.charm
```

Read files with Python's `zipfile` module and delete the archive afterwards.
Bundled libraries, such as those under `lib/` or `venv/`, show whether a
shared library fix is included. Static inspection shows what code shipped; it
does not prove how the revision behaves.
