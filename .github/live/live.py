"""Steps of the live check: three nodes on the live network, asked through their own API.

  reference  the setup before the release (1.31.1), never touched
  operator   the same setup, upgraded with the README's block pasted into a terminal
  fresh      the new setup, started from nothing

The public node is not needed: a node has caught up when its head block is a few seconds old, and what
the upgraded node says is compared with the reference at the same head block.
"""
import datetime, json, os, pty, re, select, subprocess, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

HOME = os.path.expanduser('~')
SETUPS = {'reference': 'ref_pixacore', 'operator': 'witness_pixacore_container', 'fresh': 'fresh_pixacore'}
SUMMARY = os.environ.get('GITHUB_STEP_SUMMARY')


def say(text):
    print(text, flush=True)
    if SUMMARY:
        open(SUMMARY, 'a').write('- ' + text + '\n')


def fail(text):
    say('**FAILED** ' + text)
    sys.exit(1)


def inspect(container, field):
    return subprocess.run(['docker', 'inspect', '-f', field, container], capture_output=True, text=True).stdout.strip()


def rpc(node, method, params=None, timeout=20):
    ip = inspect(SETUPS[node], '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
    if not ip:
        raise RuntimeError(f'{node} has no address')
    body = json.dumps({'jsonrpc': '2.0', 'method': method, 'params': {} if params is None else params, 'id': 1}).encode()
    answer = json.load(urllib.request.urlopen(urllib.request.Request(f'http://{ip}:7777', body), timeout=timeout))
    if 'error' in answer:
        raise RuntimeError(f"{node} {method}: {answer['error']['message'][:300]}")
    return answer['result']


def head(node):
    try:
        g = rpc(node, 'database_api.get_dynamic_global_properties', timeout=5)
    except Exception:
        return None
    t = datetime.datetime.fromisoformat(g['time']).replace(tzinfo=datetime.timezone.utc)
    return {'num': g['head_block_number'], 'id': g['head_block_id'], 'irreversible': g['last_irreversible_block_num'],
            'age': (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds()}


def restarts(node):
    return inspect(SETUPS[node], '{{.RestartCount}}')


def wait(nodes, minutes=90):
    """until the head block of every node is under 12 seconds old, three times in a row"""
    start, good = time.time(), 0
    while time.time() - start < minutes * 60:
        h = {n: head(n) for n in nodes}
        print(time.strftime('%H:%M:%S', time.gmtime()), ' '.join(f"{n} {x['num']} ({x['age']:.0f} s old)" if x else f'{n} -' for n, x in h.items()), flush=True)
        for n in nodes:
            if restarts(n) not in ('0', ''):
                fail(f'{n} stopped and was restarted {restarts(n)} time(s).')
        good = good + 1 if all(x and x['age'] < 12 for x in h.values()) else 0
        if good == 3:
            say(f"{', '.join(nodes)}: at the head of the chain after {time.time() - start:.0f} seconds, block {max(x['num'] for x in h.values())}.")
            return
        time.sleep(3 if good else 15)
    fail(f"{', '.join(nodes)} did not catch up.")


def readme_block(path):
    text = open(path).read()
    i = text.index('file of another version. Names')
    b = text.index('```bash\n', i) + 8
    return text[b:text.index('\n```', b)]


def paste(directory, block, minutes=40):
    """types the block into an interactive shell on a terminal, all at once; returns its exit status and output"""
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(directory)
        os.environ.update(PS1='READY> ', TERM='dumb')
        os.execvp('bash', ['bash', '--noprofile', '--norc', '-i'])
    out = b''

    def until(mark, seconds):
        nonlocal out
        end, start = time.time() + seconds, len(out)
        while time.time() < end:
            if select.select([fd], [], [], 1)[0]:
                data = os.read(fd, 65536)
                out += data
                sys.stdout.buffer.write(data); sys.stdout.flush()
                if mark in out[start:]:
                    return
        fail(f'no {mark!r} within {seconds} seconds')

    until(b'READY> ', 20)
    os.write(fd, (block + '\n').encode())
    until(b'READY> ', minutes * 60)      # the prompt comes back once the whole block has ended
    os.write(fd, b'echo "STATUS=$?"\n')
    until(b'READY> ', 20)
    os.write(fd, b'exit\n')
    status = re.findall(rb'STATUS=(\d+)', out)[-1].decode()
    os.waitpid(pid, 0)
    return int(status), out.decode(errors='replace')


def step_missing():
    """the image is not on Docker Hub: the block has to end at the pull and leave the old node alone"""
    before = inspect(SETUPS['operator'], '{{.Id}} {{.State.StartedAt}}')
    status, _ = paste(f'{HOME}/operator', readme_block(f'{HOME}/operator.new/README.md'))
    after = inspect(SETUPS['operator'], '{{.Id}} {{.State.StartedAt}}')
    h = head('operator')
    if status == 0 or before != after or not h or h['age'] > 30:
        fail(f'image missing: status {status}, container before {before}, after {after}, head {h}')
    say(f"Image not on Docker Hub: the pasted block ended with status {status}, the old node kept running (head {h['age']:.0f} s old).")


def step_upgrade():
    old = rpc('operator', 'database_api.get_version')['blockchain_version']
    seen = []
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            h = head('operator')
            seen.append((time.time(), bool(h), h['age'] if h else None))
            time.sleep(1)
    w = threading.Thread(target=watch, daemon=True); w.start()
    start = time.time()
    status, _ = paste(f'{HOME}/operator', readme_block(f'{HOME}/operator.new/README.md'))
    print(f'\nstatus {status}, {time.time() - start:.0f} s')
    if status:
        fail(f'the pasted block ended with status {status}')
    wait(['operator'], 30)
    stop.set(); w.join()
    away = [t for t, up, age in seen if not up or age > 12]
    new = rpc('operator', 'database_api.get_version')
    ps = subprocess.run(['docker', 'compose', 'ps'], cwd=f'{HOME}/operator', capture_output=True, text=True).stdout
    print(ps)
    if old != '1.31.1' or new['blockchain_version'] != '1.32.1' or new['node_type'] != 'mainnet' or ' Up ' not in ps:
        fail(f'versions {old} -> {new}, {ps}')
    if new['hive_revision'] != os.environ['PIXACORE']:
        fail(f"revision {new['hive_revision']}")
    say(f"Upgrade {old} -> {new['blockchain_version']} ({new['hive_revision'][:8]}) by the README's block: status 0, `docker compose ps` says Up, "
        f"away from the head of the chain for {away[-1] - away[0]:.0f} seconds.")


NEW = {'accounts': {'conversion_power_limit', 'conversion_power_used', 'conversion_power_returns', 'transfer_restricted', 'vote_restricted'},
       'witnesses': {'transfer_blacklist_size', 'vote_blacklist_size'}, 'PXS conversions': {'max_payout'}}
LISTS = [
    ('accounts', 'list_accounts', 'accounts', '', lambda o: o['name'], 'by_name'),
    ('witnesses', 'list_witnesses', 'witnesses', '', lambda o: o['owner'], 'by_name'),
    ('witness votes', 'list_witness_votes', 'votes', ['', ''], lambda o: [o['witness'], o['account']], 'by_witness_account'),
    ('PXS conversions', 'list_pxs_conversion_requests', 'requests', ['1970-01-01T00:00:00', 0], lambda o: [o['conversion_date'], o['id']], 'by_conversion_date'),
    ('PIXA conversions', 'list_collateralized_conversion_requests', 'requests', [''], lambda o: [o['owner'], o['requestid']], 'by_account'),
    ('savings withdrawals', 'list_savings_withdrawals', 'withdrawals', ['1970-01-01T00:00:00', '', 0], lambda o: [o['complete'], o['to'], o['id']], 'by_complete_from_id'),
    ('market orders', 'list_limit_orders', 'orders', ['', 0], lambda o: [o['seller'], o['orderid']], 'by_account'),
    ('escrows', 'list_escrows', 'escrows', ['', 0], lambda o: [o['from'], o['escrow_id']], 'by_from_id'),
]
SINGLE = ['get_dynamic_global_properties', 'get_feed_history', 'get_reward_funds', 'get_witness_schedule', 'get_active_witnesses', 'get_hardfork_properties', 'get_current_price_feed']


def pages(node, method, key, start, nxt, order):
    out = []
    while True:
        got = rpc(node, 'database_api.' + method, {'start': start, 'limit': 1000, 'order': order})[key]
        out += got[1:] if out else got
        if len(got) < 1000:
            return out
        start = nxt(out[-1])


def same_head(nodes, ask):
    """asks both nodes; the answers count only if both had the same head block before and after"""
    for _ in range(60):
        a = [head(n) for n in nodes]
        if all(a) and a[0]['id'] == a[1]['id']:
            with ThreadPoolExecutor(2) as pool:
                got = list(pool.map(ask, nodes))
            b = [head(n) for n in nodes]
            if all(b) and {x['id'] for x in a + b} == {a[0]['id']}:
                return a[0]['num'], got
        time.sleep(.4)
    fail('the two nodes never had the same head block for the length of a question')


def step_compare(node):
    nodes, bad, text = ['reference', node], 0, []
    for name, method, key, start, nxt, order in LISTS:
        num, (a, b) = same_head(nodes, lambda n: pages(n, method, key, start, nxt, order))
        cut = lambda o: {k: v for k, v in o.items() if k not in NEW.get(name, ())}
        diff = [(cut(x), cut(y)) for x, y in zip(a, b) if cut(x) != cut(y)]
        print(f'{name} at block {num}: {len(a)} / {len(b)}, different {len(diff)}')
        for x, y in diff[:2]:
            print('   ', {k: (x.get(k), y.get(k)) for k in set(x) | set(y) if x.get(k) != y.get(k)})
        bad += len(diff) + abs(len(a) - len(b))
        text.append(f'{len(a)} {name}')
    for method in SINGLE:
        num, (a, b) = same_head(nodes, lambda n: rpc(n, 'database_api.' + method))
        print(f'{method} at block {num}:', 'same' if a == b else {k: (a.get(k), b.get(k)) for k in set(a) | set(b) if a.get(k) != b.get(k)})
        bad += a != b
    if not len(text) or text[0].startswith('0 ') or text[1].startswith('0 '):
        fail('nothing was compared')
    if bad:
        fail(f'{node} differs from the reference in {bad} places')
    say(f"State of {node} compared with the 1.31.1 node: {', '.join(text)} and {len(SINGLE)} single answers, all the same.")


def step_follow(minutes):
    """both new nodes and the reference follow the chain; every block they show as head has the same id"""
    nodes, ids, ages, end = list(SETUPS), {n: {} for n in SETUPS}, {n: [] for n in SETUPS}, time.time() + minutes * 60
    while time.time() < end:
        for n in nodes:
            h = head(n)
            if not h:
                fail(f'{n} does not answer')
            ids[n][h['num']] = h['id']; ages[n].append(h['age'])
        time.sleep(1)
    for n in nodes[1:]:
        common = [k for k in ids[n] if k in ids['reference']]
        other = [k for k in common if ids[n][k] != ids['reference'][k]]
        print(n, len(common), 'heights in common, different', other)
        if len(common) < minutes * 8 or other:
            fail(f'{n}: {len(common)} heights in common, other block at {other}')
    if any(restarts(n) != '0' for n in nodes):
        fail('a node was restarted')
    h = {n: head(n) for n in nodes}
    print(h)
    say(f"{minutes} minutes side by side: {len(ids['operator'])} blocks, the same block at every height on all three nodes; "
        + ', '.join(f"{n} at most {max(ages[n]):.0f} s behind" for n in nodes) + f"; final up to block {h['operator']['irreversible']} of {h['operator']['num']}.")


globals()['step_' + sys.argv[1]](*[int(x) if x.isdigit() else x for x in sys.argv[2:]]) if sys.argv[1] != 'wait' else wait(sys.argv[2:])
