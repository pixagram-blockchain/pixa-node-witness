# Pixagram witness

Minimal docker-compose stack for a Pixagram witness node. It joins the network
over P2P through its seed nodes, validates blocks and produces blocks in
your scheduled slot, and publishes a price feed. No HAF, no PostgreSQL, no
Hivemind, no public API.

Four plugins are loaded: `witness` to produce blocks, plus `database_api`,
`condenser_api` and `network_broadcast_api` so the price feed can broadcast
**through this node** rather than through somebody else's. hived's HTTP endpoint listens only inside
the compose network — it is not published to the host or the internet.

For general chain queries use `https://api.pixagram.com`; this node is not an
API node.

If you want the social API (`bridge.*`, follow, tags), you want an API node
instead — that is a different, much heavier stack:
[pixagram-blockchain/pixa-node-api](https://github.com/pixagram-blockchain/pixa-node-api).

**The repository's name.** This repository is `pixa-node-witness`; until December 2026 it was
`witness`. A clone made under the earlier name keeps working, because GitHub redirects it. Keep
the directory you have, under the name it has: Compose names the setup's network after the
directory, and a second clone beside a running node would fight it for the container names. To
point an existing clone at the new name:

```bash
git remote set-url origin https://github.com/pixagram-blockchain/pixa-node-witness.git
```

---

## ⚠️ Required edits before first start

**1. `pixagram/config.ini`** — uncomment these two lines and fill them in:

```ini
witness     = "your_witness_account"        # ← your registered witness account
private-key = 5xxxxxxxxxxxxxxxxxxxxxx...    # ← your witness SIGNING key (WIF)
```

They ship commented out deliberately. hived parses `private-key` while the
witness plugin initialises and aborts outright if the option is present but
empty — `unable to parse private key` — so leaving a bare `private-key =` in
the file gives you a crash loop rather than a node that simply does not
produce.

| What | What to put there |
|---|---|
| `witness` | Your witness account name, as registered on chain with `witness_update_operation`. It must be set on-chain **before** this node can be scheduled. |
| `private-key` | The signing key (WIF, starts with `5`) matching the `block_signing_key` on your witness object. **Not** your owner key and **not** your active key. |

**2. `.env`** — for the price feed:

```bash
cat > .env <<'EOF'
WITNESS_ACCOUNT=your-account
WITNESS_WIF=your-ACTIVE-key
EOF
chmod 600 .env
```

The two keys are different, and mixing them up is a common mistake.
`config.ini` takes your **signing** key, which signs blocks. `.env` takes your
account's **active** key, which signs the `feed_publish` operation.

**Treat `config.ini` as secret.** That WIF lets anyone produce blocks as your
witness — or miss them, which gets your witness disabled. `.gitignore` covers
`.env` and the datadir but **not** `config.ini`, because the file is tracked as
a template. Once you fill in your key, `chmod 600` it and never commit it.

**Then protect it from `git pull`.** Because the file is tracked, a later
`git pull` — or any `git reset --hard` — replaces your filled-in copy with the
placeholder version. This failure is quiet and delayed: hived reads `config.ini`
once at startup and never again, so the running node keeps producing normally
and nothing looks wrong. It stops producing the next time the container
restarts, which may be days later. Tell git to leave your copy alone:

```bash
chmod 600 pixagram/config.ini
git update-index --skip-worktree pixagram/config.ini
```

`git ls-files -v pixagram/config.ini` should then print a leading `S`. To pick
up a genuine upstream change to the template later:

```bash
git update-index --no-skip-worktree pixagram/config.ini
cp pixagram/config.ini pixagram/config.ini.mine    # your identity, kept aside
git stash && git pull && git stash pop             # resolve any conflict
git update-index --skip-worktree pixagram/config.ini
```

---

## ⚠️ Required: a synchronised clock

Your machine must run an NTP daemon. This is not a nicety: a witness with a
drifting clock silently costs **other** witnesses their blocks.

Block slots are 3 seconds, and hived decides when to produce from the local
system clock. If your clock is a second or two slow, your block goes out that
late in real time and reaches your peers at the boundary of the *next* witness's
slot. That witness has not seen your block, so it builds on the previous head,
produces a competing block at the same height, and loses the fork race. It is
recorded as a missed block **for them**.

That is the part worth understanding: **the penalty lands on the next witness in
the schedule, not on you.** Your own `total_missed` stays clean while you cost
the network blocks, so you will never notice it from your own numbers.

This is not hypothetical. One Pixagram witness ran 2.672 s slow and was
responsible for 121 of the 123 same-height block collisions on the network; a
single witness on the far side of the world absorbed 109 missed blocks because
of it. Installing an NTP daemon brought the offset to 3 ms and the misses
stopped immediately — the next 3.5 hours produced 4163 blocks from 4163 slots,
with not one empty.

**Check what you have:**

```bash
timedatectl | grep -E 'synchronized|NTP service'
```

You want `System clock synchronized: yes` and an active NTP service. Ubuntu
ships `systemd-timesyncd` enabled and most cloud images do the right thing, but
**Debian cloud images frequently ship with no time daemon at all** — which is
exactly how the incident above happened.

**If it is missing:**

```bash
sudo apt-get update && sudo apt-get install -y chrony
sudo systemctl enable --now chrony
```

Make sure it is `enabled`, not merely started, or it will not survive a reboot.

**Verify the real offset.** Do not trust `timedatectl` alone, and do not compare
`date` over SSH from your laptop — connection latency swamps the number you are
trying to measure. Ask an NTP server from the machine itself:

```bash
python3 - <<'PY'
import socket, struct, time, statistics
def probe(host):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(4)
    try:
        t1 = time.time(); s.sendto(b'\x1b' + 47 * b'\0', (host, 123))
        d, _ = s.recvfrom(1024); t4 = time.time()
    finally:
        s.close()
    u = struct.unpack('!12I', d[:48])
    t2 = u[8] + u[9] / 2**32 - 2208988800
    t3 = u[10] + u[11] / 2**32 - 2208988800
    return ((t2 - t1) + (t3 - t4)) / 2
offsets = []
for host in ('pool.ntp.org', 'time.google.com', 'time.cloudflare.com'):
    for _ in range(3):
        try: offsets.append(probe(host))
        except Exception: pass
print(f'clock offset: {statistics.median(offsets):+.4f}s  ({len(offsets)} samples)'
      if offsets else 'could not reach any NTP server')
PY
```

Under ~50 ms is fine. Past roughly half a second you are costing your neighbours
in the schedule real blocks.

---

## Sizing

Measured on a production Pixagram node, except where marked.

| | Full API node (measured) | Witness only |
|---|---:|---:|
| RAM | 5.4 GB | ~1.0–1.5 GB *(estimate)* |
| CPU, steady state | 0.21 vCPU | below that |
| Disk, chain data | 5.1 GB | ~0.4 GB |
| Containers | 9 | 2 |

**Recommended: 2 vCPU / 4 GB / 50 GB SSD.** 4 vCPU / 8 GB / 100 GB gives
comfortable headroom for chain growth and costs little more.

The witness RAM figure is derived rather than measured: a full consensus node
measured 2 224 MB with `account_history_rocksdb` enabled, and that plugin's
rocksdb cache is the bulk of what disappears when it is off. Treat ~1.5 GB as
the working assumption.

Nearly all of the saving comes from one plugin. `account_history_rocksdb`
accounted for **1.2 GB of a 1.57 GB datadir** — 76% of the disk — plus a large
in-memory cache. A witness answers no history queries.

---

## Start

```bash
docker compose up -d
docker compose logs -f pixacore
```

The node syncs from its seed nodes over P2P, then follows live blocks. Once it is
caught up and your witness is in the active schedule you will see:

```
witness_plugin.cpp:423   Generated block #N with timestamp ...
```

If instead you see:

```
witness_plugin.cpp:338   Won't produce block because I don't have the private key for PIX...
```

your `private-key` does not match your witness's on-chain `block_signing_key`.
Fix it and restart.

---

## Ports

| Port | Exposure | Required |
|---|---|---|
| `2001/tcp` | **open to `0.0.0.0/0`** | **yes** — no P2P, no sync, no blocks |
| `7777/tcp` | compose network only | internal; **not** published to the host |

2001 is the only published port. 7777 carries the price feed's traffic to hived
over the internal docker network and has no host binding at all, so it is
unreachable from outside the machine. Do not add one: a witness serving a
public API attracts load that makes it miss blocks.

### Seed nodes

A node that knows no peer yet finds the network through its seed nodes, the
public API nodes on their port 2001. One that answers is enough: the node learns
the other peers from it and keeps them in `pixagram/p2p/`.

| Seed | Where it is set |
|---|---|
| `api.pixagram.com:2001` | `pixagram/config.ini` |
| `pixarex.net:2001`, `merlion.surf:2001`, `blockforge.lol:2001`, `boitata.quest:2001`, `pixa-dubai.xyz:2001` | hived's command line in `docker-compose.yml` |

The five are in the compose file and not in `config.ini` because your `config.ini`
is kept away from `git pull` ("Required edits before first start", above):
a seed added to the template would not reach you, and would stop your next pull.
A witness that already runs has its peers and needs none of them.

A node that stays at block 0 and logs
`No P2P data (block/transaction) received in last 30 seconds` reaches no seed:
check that port 2001 can go out as well as come in.

---

## Two settings you must NOT copy from the bootstrap node

```ini
enable-stale-production = true
required-participation  = 0
```

The node that starts the chain carries both, because it has to produce blocks
alone with no peers. On a node joining an existing network they remove exactly
the protections you want: the first makes you build on a chain you already know
is stale, the second drops the check that stops you producing during a network
split. Leave both unset, as they are in the shipped config.

---

## Verify it is actually working

This node exposes no API, so check it from the outside and from its logs.

```bash
# your witness object - signing key and, more importantly, missed count
curl -s -X POST https://api.pixagram.com -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","method":"condenser_api.get_witness_by_account","params":["your-account"],"id":1}'

# is your node keeping up?
docker compose logs --tail=50 pixacore | grep -E "Generated block|Syncing|entering live mode"

# would it still produce after a restart? both lines must be present and uncommented
grep -E '^(witness|private-key)[[:space:]]*=' pixagram/config.ini
```

`total_missed` is the number that matters. If it climbs, your node is not
producing when scheduled.

---

## Files

| Path | Purpose |
|---|---|
| `docker-compose.yml` | `pixacore` (hived, `pixarex/pixacore:1.32.1`, with five of its [seed nodes](#seed-nodes)), `bigmac-feed` (`pixarex/bigmac-feed:v1.6.0`), and `init_permissions`, a one-shot that gives `pixagram/` to uid 1000 before the node starts |
| `pixagram/config.ini` | hived config — witness plus the two APIs the feed needs |
| `.env` | `WITNESS_ACCOUNT` and `WITNESS_WIF` for the feed (git-ignored) |
| `pixagram/` | mounted as the datadir; holds `blockchain/`, `p2p/` after first run |

## Operating

```bash
docker compose ps                    # status
docker compose logs -f pixacore      # follow logs
docker compose restart pixacore      # after a config edit
docker compose down                  # stop
```

## Resetting / resyncing from genesis

```bash
docker compose down
sudo rm -rf pixagram/blockchain pixagram/p2p pixagram/logs pixagram/*.log
docker compose up -d
```

`config.ini` and `.env` are preserved.

`block_log*` is the chain itself — never delete it on a node you intend to keep.
Everything else under `blockchain/` is derived state and is rebuilt by a replay:

```bash
docker compose down
rm -f pixagram/blockchain/shared_memory.bin
HIVED_EXTRA_ARGS=--replay-blockchain docker compose up -d pixacore
# once it logs "entering live mode":
docker compose up -d
```

## Upgrading to 1.32.1 (hardfork 32)

Hardfork 32 is set for **2026-12-31 12:00:00 UTC**. It limits conversions between PIXA and PXS by the
PXP an account holds, stops new PXS earlier when the debt ratio rises, and gives the witnesses two
lists that restrict an account while 17 of them name it ([below](#the-two-witness-lists)). It starts
at that time if 17 of the 21 scheduled witnesses run 1.32.1. If fewer do, the chain keeps the old
rules until the seventeenth does.

Every node needs 1.32.1, and a witness needs it before that time. Until the hardfork, nodes on 1.31.1
and on 1.32.1 run side by side. A node on 1.31.1 does not know the hardfork and stops following the
chain at it, and from then on the network rejects blocks signed by a witness on an older version. You
can go back to 1.31.1 until the hardfork, also with one replay, and not after it. To go back, put
`pixarex/pixacore:1.31.1` into `docker-compose.yml` and run the commands below from
`docker compose pull pixacore` on.

The upgrade is a pull and a one-off replay of the block log, because 1.32.1 cannot read the state
file of another version. Names, data directory, `config.ini` and `.env` stay as they are.

```bash
git pull &&                                # picks up the 1.32.1 tag in docker-compose.yml
grep 'pixarex/pixacore:1.32.1' docker-compose.yml &&   # shows the new image. If nothing comes, see below
docker compose pull pixacore &&            # the old node keeps producing while the image downloads
docker compose stop pixacore &&
HIVED_EXTRA_ARGS="--force-replay --exit-before-sync" docker compose run --rm --no-deps pixacore &&
docker compose up -d                       # the node and the price feed
```

Paste it as one block: with `&&` a line runs only if the one before it worked. So if the image
can't be downloaded, the old node keeps running and nothing has changed. Try again later.

At the end `docker compose ps` has to show the node as `Up`. Ctrl+C or a lost SSH connection during the
replay leaves it off or restarting. Then paste the block again.

The replay reads the block log on your own disk. For 3.3 million blocks it took one minute on a
server with 4 cores, and up to three on a busy one, so a witness misses one to three blocks.

If your node is stopped and the new image can't be downloaded, this starts the old one again, without
a replay, as long as 1.32.1 has never run on your data:

```bash
sed -i 's#pixarex/pixacore:1.32.1#pixarex/pixacore:1.31.1#' docker-compose.yml && docker compose up -d
```

Before the next try, `git checkout docker-compose.yml` takes that change back.

Keep the node running on 2026-12-31 around 12:00 UTC, with the right time (NTP). If only 17
witnesses have upgraded, the hardfork waits for each one of them that is away.

A node that is still on 1.31.1 after the hardfork comes back with the same steps. It then fetches the
blocks since the hardfork from its peers, and your witness produces again once it has caught up.

If `git pull` refuses because of local changes to `docker-compose.yml`, or if the tag is not 1.32.1
after it (for example because you went back to 1.31.1 before), look at your changes with
`git diff docker-compose.yml`. If only the tag of the `pixacore` image is changed,
`git checkout docker-compose.yml` drops that change, and the pull then brings the right line. If it
shows more, for example settings of the price feed, move those to `docker-compose.override.yml`
first. A node that already runs 1.32.1 needs none of the other commands.

An image with the number 1.32.0 was never released. If you have one, replace it with 1.32.1.

A node still on 1.30.1 has been off the chain since hardfork 31. It goes straight to 1.32.1 with
`docker compose down --remove-orphans` in place of `docker compose stop pixacore`, because its
service had another name ([Upgrading to 1.31.1](#upgrading-to-1311-hardfork-31)).

After your next block, check what your witness reports:

```bash
curl -s -X POST https://api.pixagram.com -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","method":"condenser_api.get_witness_by_account","params":["your-account"],"id":1}' \
  | grep -oE '"(running_version|hardfork_version_vote|hardfork_time_vote)":"[^"]*"'
```

It has to say `"running_version":"1.32.1"`, `"hardfork_version_vote":"1.32.0"` and
`"hardfork_time_vote":"2026-12-31T12:00:00"`. The vote says 1.32.0 because that is the version of the
hardfork itself. A witness that upgrades only after the hardfork keeps its older vote there, and that
does no harm.

### The two witness lists

From hardfork 32 on, a witness can publish two lists of accounts. An account is restricted while 17 of
the 21 counting witnesses name it on the same list:

| List | Key in `witness_set_properties` | What the account cannot do |
|---|---|---|
| Transfer blacklist | `transfer_blacklist_add`, `transfer_blacklist_remove` | move value out: transfers, conversions, market orders, NFT sales and purchases, power down to another account, new leases |
| Vote blacklist | `vote_blacklist_add`, `vote_blacklist_remove` | vote on posts, witnesses and proposals, set a proxy, lease out PXP |

Both start empty, and running a node adds nothing to them: whom to name is your decision, and an
empty list is a complete answer. A list is part of an operation signed with your witness
**signing** key, the one in `config.ini`, never an entry in a file here. The 21 counting witnesses
are those with the most votes, an active signing key and votes of at least 1% of all PXP. A witness
that takes the name off ends the restriction at once if fewer than 17 are left. If only the 21
change, it lasts 7 more days. While exactly 17 name an account, each of them alone can free it, even
for the length of one transaction. With 18 names it takes two.

After you publish a list, wait a minute and read it back from another node than the one that took it.
A node that has lost its connections keeps the transaction to itself and still shows it as counted.
pixagram.com and dpixa send through a public node, so ask your own node, in the directory of this
setup. For the other list write `vote`:

```bash
docker compose exec pixacore wget -qO- http://127.0.0.1:7777 \
  --post-data='{"jsonrpc":"2.0","method":"database_api.list_witness_blacklist","params":{"witness":"your-account","blacklist":"transfer","start":"","limit":1000},"id":1}'
```

`cli_wallet` sends through your own node, so send the same question to `https://api.pixagram.com` then.

You can prepare your lists before the hardfork, and publish them once it has started. A list that is
sent earlier has no effect: the chain takes the operation and ignores the lists, without an error.
There are three ways to publish a list, and all of them wait for the hardfork:

- **pixagram.com**: your own witness page shows both lists and edits them, from the hardfork on. It
  asks for your active key and never sees the signing key.
- **`@pixagram/dpixa`** 1.10.0 or later, for scripts.
- **`cli_wallet`** 1.32.1, with your signing key imported:
  `update_witness_blacklist "your-account" "transfer" ["bad-account"] [] true`. The wallet needs the
  plugin `wallet_bridge_api`, which this setup leaves out. Append it to the `plugin` line of
  `pixagram/config.ini` and restart the node, no replay needed. Then run the wallet
  [inside the node's container](https://pixa.org/wiki/node-operators/cli-wallet.html#use-it-online).

The full rules are in
[Hardfork 32](https://github.com/pixagram-blockchain/information/blob/main/07-governance/hardfork-32.md).

## Upgrading to 1.31.1 (hardfork 31)

Hardfork 31 activated on **2026-12-21 12:00:00 UTC** at block 3107583. It brought the native NFTs,
the new voting bar and the new author reward curve. A node still on 1.30.1 does not know it and
stopped following the chain at that block. This section is the record of that upgrade; a node that
missed it goes straight to 1.32.1, as described above.

1.31.1 is 1.31.0 with a build fix: 1.31.0 has no Docker image, because its image did not
build. Both vote for the same hardfork.

From this release the node is named after its repository,
[pixagram-blockchain/pixacore](https://github.com/pixagram-blockchain/pixacore): its image is
`pixarex/pixacore` (under `pixarex` on Docker Hub, as the price feed's image already is; the
images up to 1.30.1 were `pixadock/pixagram`), its service in `docker-compose.yml` is `pixacore`
and its container is `witness_pixacore_container`.

Two things change for you:

- the commands say `pixacore` where they said `pixagram`
  (`docker compose logs -f pixacore`, `docker compose restart pixacore`);
- this upgrade stops the node with `docker compose down --remove-orphans`, because the old
  service is no longer in the file and `docker compose stop pixagram` would not find it.

The data directory is still `pixagram/`: your `config.ini` with the signing key, `.env` and the
block log stay where they are and are not touched.

```bash
git pull                                   # pixarex/pixacore:1.31.1, and the service's new name
docker compose pull pixacore               # the old node keeps producing while the image downloads
docker compose down --remove-orphans       # stops the node under its old name, and the price feed
HIVED_EXTRA_ARGS="--force-replay --exit-before-sync" docker compose run --rm --no-deps pixacore
docker compose up -d                       # the node and the price feed
```

The replay takes about a minute on two cores (2.8 million blocks in December 2026), so the
witness is away for about two minutes. If the pull fails, stop there: the old node is still
running, and nothing has changed.

If `docker compose up -d` says that port 2001 is already allocated, the old container is still
running: `docker compose down --remove-orphans` was skipped. The old node goes on producing
until you run it.

After your next block, check what your witness reports:

```bash
curl -s -X POST https://api.pixagram.com -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","method":"condenser_api.get_witness_by_account","params":["your-account"],"id":1}' \
  | grep -oE '"(running_version|hardfork_version_vote|hardfork_time_vote)":"[^"]*"'
```

It has to say `"running_version":"1.31.1"`, `"hardfork_version_vote":"1.31.0"` and
`"hardfork_time_vote":"2026-12-21T12:00:00"`.

The next three sections are the record of the upgrades before 1.31.1. Today `git pull` brings 1.32.1:
a node on one of these versions goes straight to it, see
[Upgrading to 1.32.1](#upgrading-to-1321-hardfork-32).

## Upgrading to 1.30.1

1.30.1 is a maintenance release without a hardfork, so 1.30.0 and 1.30.1 nodes run side by side.
The upgrade is the usual pull and one-off replay:

```bash
git pull                                   # picks up the 1.30.1 tag in docker-compose.yml
docker compose pull pixacore
docker compose stop pixacore
HIVED_EXTRA_ARGS="--force-replay --exit-before-sync" docker compose run --rm --no-deps pixacore
docker compose up -d pixacore
```

## Upgrading to 1.30.0 (hardfork 30)

Hardfork 30 activated on **2026-10-07 12:00:00 UTC** at block 949330. A witness still on
1.29.0 keeps applying the old rules after that block and drifts from the network, so it has
to move to 1.30.0. The upgrade is the same pull and one-off replay as for 1.29.0:

```bash
git pull                                   # picks up the 1.30.0 tag in docker-compose.yml
docker compose pull pixacore
docker compose stop pixacore
HIVED_EXTRA_ARGS="--force-replay --exit-before-sync" docker compose run --rm --no-deps pixacore
docker compose up -d pixacore
```

Two HF30 rules matter when you register a new witness. It is scheduled only once it holds
approval from at least 1% of all outstanding VESTS, so registering alone is not enough to
produce blocks. And registration with the null signing key is rejected; register with the
public half of the key in `config.ini`.

## Upgrading to 1.29.0 (hardfork 29)

Hardfork 29 activated on **2026-09-18 12:00:00 UTC** at block 402205. Every witness had to run 1.29.0
before then: after activation the network rejects blocks signed by older versions, so a
witness left on 1.28.7 simply goes dark.

hived stamps its build configuration into `shared_memory.bin` and refuses a state file
written by another version ("Blockchain config from shared memory file mismatch current
version of app"), so a plain `restart` is not enough. The upgrade is a pull plus one replay
of the local `block_log`:

```bash
git pull                                   # picks up the 1.29.0 tag in docker-compose.yml
docker compose pull pixacore
docker compose stop pixacore
HIVED_EXTRA_ARGS="--force-replay --exit-before-sync" docker compose run --rm --no-deps pixacore
docker compose up -d pixacore
```

The one-off container rebuilds the state from `block_log` (about 20 seconds for the
current chain) and exits; the last line starts the witness normally. It is offline for
roughly a minute - at most one missed slot. `config.ini`, `.env` and `block_log` are
untouched.

## Price feed

The `bigmac-feed` container publishes a feed where 1 PXS tracks the price of a
Big Mac. Witnesses are expected to publish one, and a stale feed counts against
you.

It broadcasts through your own node over the compose network
(`--rpc=http://pixacore:7777`), which is the reason `database_api` and
`network_broadcast_api` are loaded. Your signed transaction never passes
through a third party.

```bash
docker compose logs -f bigmac-feed
```

The feed needs no price setting. It prices a Big Mac in the currency of the country or territory
your server is in (detected from its public IP; `--country=CH` or `--bigmac-price="7.30 CHF"` in a
`docker-compose.override.yml` picks it yourself), using the pick-up price in Pixa's
[price list](https://github.com/pixagram-blockchain/bigmac-feed/blob/main/latest.csv). If your
country has no row there, the feed still publishes, with an estimate: the median of the prices of
its region, converted into your currency. Its log says that the price is an estimate;
[report the price you pay](https://github.com/pixagram-blockchain/bigmac-feed#reporting-a-price)
and it replaces the estimate for every witness in your country. If the server's country cannot be
told, the feed publishes nothing until you set `--country` or `--bigmac-price`.

It reads PIXA's price from two markets, Coinstore's PIXA/USDT book and the
WPIXA / SWAP.HIVE pool on [Pixa Markets](https://pixa.markets), and uses their average, or the one
that answers when the other does not. When no market gives a fair value, it publishes nothing that
hour and the chain keeps your last feed.
`--token-price` is only a placeholder for that case and is off by default; do not use it to steer
the feed. To see what it would publish, without a key:

```bash
docker run --rm pixarex/bigmac-feed:v1.6.0 --dry-run --once --witness=your-account
```

It shows the detected country, its Big Mac price and whether that is an estimate, and which markets
answered.

### Moving to a new version of the feed

The feed has its own releases, and `docker-compose.yml` pins one: `pixarex/bigmac-feed:v1.6.0`
since December 2026. v1.6.0 is v1.5.0 with the estimate for a country without a price and two more
services asked for the server's country. When the pinned version moves, on a node that already
runs the pinned version of pixacore:

```bash
git pull                                   # the new image tag
docker compose up -d --no-deps bigmac-feed # pulls it and starts the feed again; the node keeps running
docker compose logs --tail 20 bigmac-feed
```

Keep the `--no-deps`. Without it Compose also starts `pixacore` again when its image tag moved in the
same pull, and a node that jumps to a new version without its replay stops. A node on an older
version gets the feed with [Upgrading to 1.32.1](#upgrading-to-1321-hardfork-32) instead. If a
`docker-compose.override.yml` of yours has an `image:` line for `bigmac-feed`, it overrides the
repository's: take it out, or the feed stays on the version it names.

Remove the service if you publish your feed by other means.
