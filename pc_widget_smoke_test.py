#!/usr/bin/env python3
"""
pc_widget_smoke_test — end-to-end check of the PC bubble widget against an
in-process fake Tail Bridge (same endpoints/auth/pruning semantics as
tail_bridge/bridge_server.py). Qt runs offscreen, so this works headless.

Run with the project venv:
  ./py_habits_widget/bin/python pc_widget_smoke_test.py
"""

import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

TOKEN = 'smoke-test-token'
STATE = {
    'config': {'version': 1, 'habits': []},
    'events': [],
}


class FakeBridge(BaseHTTPRequestHandler):
    """Mirrors the /api/v1/pc_widget/* endpoints of bridge_server.py."""

    def log_message(self, *args):
        pass

    def _authed(self) -> bool:
        return self.headers.get('X-App-Auth') == TOKEN

    def _send(self, code: int, body: dict):
        data = json.dumps(body).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._authed():
            return self._send(403, {'detail': 'Forbidden'})
        if self.path == '/api/v1/pc_widget/config':
            return self._send(200, STATE['config'])
        if self.path == '/api/v1/pc_widget/events':
            return self._send(200, {'version': 1, 'events': STATE['events']})
        self._send(404, {'detail': 'not found'})

    def do_POST(self):
        if not self._authed():
            return self._send(403, {'detail': 'Forbidden'})
        length = int(self.headers.get('Content-Length') or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
        except ValueError:
            return self._send(400, {'detail': 'bad json'})
        if self.path == '/api/v1/pc_widget/config':
            STATE['config'] = payload
            return self._send(200, {'status': 'ok'})
        if self.path == '/api/v1/pc_widget/event':
            event_id = 'pc-{}-fake01'.format(int(time.time() * 1000))
            kind = payload.get('kind')
            payload['kind'] = kind if kind in (
                'session', 'tap', 'toggle_pc_widget_habit',
                'session_edit', 'session_delete') else 'tap'
            payload['id'] = event_id
            STATE['events'].append(payload)
            return self._send(200, {'status': 'queued', 'id': event_id})
        if self.path == '/api/v1/pc_widget/acks':
            done = set(payload.get('processed') or [])
            STATE['events'] = [e for e in STATE['events']
                               if e.get('id') not in done]
            return self._send(200, {'status': 'ok', 'remaining': len(STATE['events'])})
        self._send(404, {'detail': 'not found'})


def start_fake_bridge():
    server = ThreadingHTTPServer(('127.0.0.1', 0), FakeBridge)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, 'http://127.0.0.1:{}'.format(server.server_address[1])


def post_acks_like_phone(ids):
    """Phone-side ack call (what PcEventQueueProcessor does)."""
    req = urllib.request.Request(
        'http://127.0.0.1:{}/api/v1/pc_widget/acks'.format(BRIDGE_PORT),
        data=json.dumps({'processed': ids}).encode('utf-8'),
        headers={'X-App-Auth': TOKEN, 'Content-Type': 'application/json'},
        method='POST')
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode('utf-8'))


BRIDGE_PORT = None


def main() -> int:
    global BRIDGE_PORT
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    server, base_url = start_fake_bridge()
    BRIDGE_PORT = server.server_address[1]
    os.environ['PC_WIDGET_BRIDGE_URL'] = base_url
    os.environ['PC_WIDGET_TOKEN'] = TOKEN

    import pc_widget_sync as sync
    import pc_widget_stats as stats_mod

    # keep effective-points sources deterministic: never read the real
    # ~/.config overrides or ~/habitsdb/Manual_backups during the test
    stats_mod.OVERRIDES_PATH = os.path.join(tempfile.gettempdir(),
                                            'pc_widget_smoke_no_ovr.json')
    stats_mod.BACKUP_GLOBS = os.path.join(tempfile.gettempdir(),
                                          'pc_widget_smoke_no_bk_*.json')
    failures = []

    def check(label, ok):
        print('  {} {}'.format('PASS' if ok else 'FAIL', label))
        if not ok:
            failures.append(label)

    # ── sync layer ──────────────────────────────────────────────────────
    print('[1] sync layer against fake bridge')
    check('token resolved from env', sync.resolve_token() == TOKEN)
    check('bridge_available', sync.bridge_available())

    habits = sync.load_config()
    check('empty config → []', habits == [])

    STATE['config'] = {'version': 1, 'habits': [
        {'name': 'Meditation', 'icon': 'lotus', 'minutes_primary': True,
         'divider': 30, 'inverted_binary': False, 'no_points': False},
        {'name': 'Reading', 'icon': None, 'minutes_primary': False,
         'inverted_binary': False, 'no_points': False},
        {'name': '', 'icon': None},          # malformed → dropped
        'garbage',                            # malformed → dropped
    ]}
    habits = sync.load_config()
    check('config parsed + validated', habits == [
        {'name': 'Meditation', 'icon': 'lotus', 'minutes_primary': True,
         'divider': 30, 'inverted_binary': False, 'no_points': False,
         'minutes_fallback': None, 'secondary_fallback': None,
         'disabled': None},
        {'name': 'Reading', 'icon': None, 'minutes_primary': False,
         'divider': None, 'inverted_binary': False, 'no_points': False,
         'minutes_fallback': None, 'secondary_fallback': None,
         'disabled': None},
    ])
    # newer apps also send the remaining effective-points inputs
    STATE['config']['habits'][0].update(
        minutes_fallback='value2', secondary_fallback=True, disabled=False)
    STATE['config']['habits'][1].update(minutes_fallback='bogus')
    probe = sync.load_config()
    check('config effective-points extras pass through',
          probe[0]['minutes_fallback'] == 'value2'
          and probe[0]['secondary_fallback'] is True
          and probe[0]['disabled'] is False
          and probe[1]['minutes_fallback'] is None)
    STATE['config']['habits'][0].pop('minutes_fallback')
    STATE['config']['habits'][0].pop('secondary_fallback')
    STATE['config']['habits'][0].pop('disabled')
    STATE['config']['habits'][1].pop('minutes_fallback')
    # True flags pass through untouched — probed here so the live widget
    # fixture stays scoring-neutral (Reading keeps earning its 2 pts)
    STATE['config']['habits'][1].update(inverted_binary=True, no_points=True)
    probe = sync.load_config()
    check('config True flags pass through',
          probe[1]['inverted_binary'] is True and probe[1]['no_points'] is True)
    STATE['config']['habits'][1].update(inverted_binary=False, no_points=False)

    start = datetime.now() - timedelta(minutes=25)
    event_id = sync.append_event('Meditation', kind='session',
                                 start=start, minutes=25)
    check('event queued, server-assigned id', bool(event_id))
    pending = sync.pending_events()
    check('pending shows 1 event for Meditation',
          pending is not None and len(pending) == 1
          and pending[0]['habit'] == 'Meditation')
    check('event carries real start time',
          pending and pending[0]['start'] == start.strftime('%H:%M:%S')
          and pending[0]['minutes'] == 25)
    check('pending_event_ids compat', sync.pending_event_ids() == {event_id})

    result = post_acks_like_phone([event_id])
    check('phone ack prunes server queue',
          result.get('remaining') == 0 and sync.pending_events() == [])

    # ── history log + correction events ─────────────────────────────────
    print('[1b] history log + corrections')
    import pc_widget_history as history
    history.HISTORY_FILE = os.path.join(
        tempfile.gettempdir(), 'pc_widget_smoke_history.json')
    if os.path.exists(history.HISTORY_FILE):
        os.remove(history.HISTORY_FILE)

    history.record_event('Meditation', 'session', start, datetime.now(),
                         25, event_id='pc-test-0001')
    history.record_event('Reading', 'tap', datetime.now(), datetime.now(),
                         0, event_id='pc-test-0002')
    entries = history.today_entries()
    check('history: newest first',
          [e['id'] for e in entries][:2] == ['pc-test-0002', 'pc-test-0001'])
    local_id = history.record_event('Reading', 'tap', datetime.now(),
                                    datetime.now(), 0)
    check('history: failed bridge write flagged', local_id.startswith('local-'))
    # remove it again: a leftover failed entry would (correctly) be
    # replayed at widget construction below — the startup flush is
    # covered explicitly in [7b], so keep this fixture's backlog empty
    history.remove_entry(local_id)

    check('corrections gated until the phone advertises event_kinds',
          not sync.corrections_supported())
    STATE['config']['event_kinds'] = ['session', 'tap',
                                      'session_edit', 'session_delete']
    check('corrections supported once advertised',
          sync.corrections_supported())

    prev = history.update_entry('pc-test-0001', start, datetime.now(), 30)
    check('history edit returns the orig payload',
          prev is not None and prev['minutes'] == 25
          and prev['kind'] == 'session')
    check('session_edit queued',
          bool(sync.append_correction_event(
              'Meditation', 'session_edit', prev, start=start,
              end=datetime.now(), minutes=30)))
    corr = [e for e in sync.pending_events()
            if e.get('kind') == 'session_edit']
    check('correction carries ref_id + orig',
          corr and corr[0]['ref_id'] == 'pc-test-0001'
          and corr[0]['orig']['minutes'] == 25)

    gone = history.remove_entry('pc-test-0002')
    check('history delete returns the removed entry',
          gone is not None and gone['id'] == 'pc-test-0002')
    check('session_delete queued',
          bool(sync.append_correction_event('Reading', 'session_delete',
                                            gone)))
    check('unknown correction action refused',
          sync.append_correction_event('Reading', 'explode', gone) is None)

    post_acks_like_phone([e['id'] for e in sync.pending_events()])
    del STATE['config']['event_kinds']

    # ── widget layer (offscreen Qt) ─────────────────────────────────────
    print('[2] offscreen widget')
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtCore import QTimer, QEventLoop
    from pc_bubble_widget import BubbleWidget
    import pc_bubble_widget as widget_mod

    # never touch the real ~/.config state file while testing
    widget_mod.STATE_FILE = os.path.join(
        tempfile.gettempdir(), 'pc_widget_smoke_state.json')
    if os.path.exists(widget_mod.STATE_FILE):
        os.remove(widget_mod.STATE_FILE)   # a crashed run must not leak
                                           # its timers into the next one

    # deterministic tooltip stats: temp habitsdb with known today counts
    tmp_db = os.path.join(tempfile.gettempdir(),
                          'pc_widget_smoke_habitsdb.json')
    today = date.today().isoformat()
    with open(tmp_db, 'w') as f:
        # Meditation is minutes-primary: its raw slot is the session
        # tally, minutes live in the minutes:<habit> slot (150/30 = 5
        # pts, keeping the bubble total at 7 pts with Reading's 2)
        json.dump({'Meditation': {today: 5},
                   'minutes:Meditation': {today: 150},
                   'Reading': {today: 2}}, f)

    app = QApplication([])
    bubble = BubbleWidget()
    bubble.stats = widget_mod.HabitStats(tmp_db)
    check('squares built from bridge config',
          [s.habit_name for s in bubble.squares] == ['Meditation', 'Reading'])
    check('clean history → no replay armed at startup',
          not bubble._replay_pending)

    # config change propagates on poll
    STATE['config']['habits'].append(
        {'name': 'Stretch', 'icon': None, 'minutes_primary': False})
    bubble._poll_config()
    check('config poll adds new square',
          [s.habit_name for s in bubble.squares] ==
          ['Meditation', 'Reading', 'Stretch'])

    # tap flow: start timer, stop with backdated session
    sq = bubble.squares[0]
    bubble.on_square_clicked(sq)                       # start
    check('timer started', bubble.any_running())
    bubble.timers['Meditation'] = datetime.now() - timedelta(minutes=12)
    bubble.on_square_clicked(sq)                       # stop → event
    check('timer stopped', not bubble.any_running())
    check('pending badge = 1',
          bubble.pending_by_habit.get('Meditation') == 1)
    check('ack poll armed fast at stop time (not on the next idle tick)',
          bubble.ack_timer.isActive()
          and bubble.ack_timer.interval() == widget_mod.ACK_POLL_FAST_MS)
    check('pending tooltip explains the dot',
          'waiting for the phone'
          in '\n'.join(bubble.squares[0].tooltip_lines()))
    check('square tooltip headlines minutes + session count',
          bubble.squares[0].tooltip_lines()[:2] ==
          ['Meditation', 'today: 150 min (5 sessions)'])

    # phone acks → badge clears on poll
    evs = sync.pending_events()
    post_acks_like_phone([e['id'] for e in evs])
    bubble._poll_acks()
    check('ack poll clears badge',
          bubble.pending_by_habit.get('Meditation', 0) == 0)
    check('ack poll relaxes once the queue drains',
          bubble.ack_timer.interval() == widget_mod.ACK_POLL_IDLE_MS)
    check('ack tooltip explains the flash',
          'phone confirmed'
          in '\n'.join(bubble.squares[0].tooltip_lines()))
    bubble.squares[0].acked_flash_until = 0.0
    check('tooltip reverts to name + today line',
          bubble.squares[0].tooltip_lines() ==
          ['Meditation', 'today: 150 min (5 sessions)'])

    # ── auto-stop countdown (visible debounce) ──────────────────────────
    print('[2b] auto-stop countdown')
    bubble.on_square_clicked(bubble.squares[0])       # start Meditation
    sess_start = datetime.now() - timedelta(minutes=10)
    bubble.timers['Meditation'] = sess_start
    bubble.request_auto_stop('Meditation', countdown_s=30, deduct_s=35)
    countdown = bubble._grace_timers.get('Meditation')
    check('countdown keeps the timer running (not stopped yet)',
          'Meditation' in bubble.timers)
    check('countdown timer armed single-shot for the full duration',
          countdown is not None and countdown.isActive() and countdown.isSingleShot()
          and countdown.interval() == 30_000)
    check('square shows the countdown box (top-left digits)',
          bubble.squares[0].countdown_left is not None
          and bubble.squares[0].countdown_left <= 30)
    check('timer in countdown counts as not-running for auto-detect',
          'Meditation' in bubble.timers
          and 'Meditation' in bubble.pending_auto_stops)

    # returning before zero continues the SAME session
    bubble.cancel_pending_stop('Meditation')
    check('return before zero continues the session',
          'Meditation' in bubble.timers
          and 'Meditation' not in bubble.pending_auto_stops
          and 'Meditation' not in bubble._grace_timers)
    check('countdown box cleared on cancel',
          bubble.squares[0].countdown_left is None)

    # countdown expiry → one event, idle+countdown deducted from the end
    bubble.request_auto_stop('Meditation', countdown_s=30, deduct_s=35)
    n_events = len(STATE['events'])
    bubble._finalize_auto_stop('Meditation')
    new_evs = STATE['events'][n_events:]
    check('countdown expiry queues exactly one event',
          len(new_evs) == 1 and new_evs[0]['habit'] == 'Meditation')
    end_secs = sum(int(x) * m for x, m in zip(
        new_evs[0]['end'].split(':'), (3600, 60, 1))) if new_evs else -1
    exp = datetime.now() - timedelta(seconds=35)
    exp_secs = exp.hour * 3600 + exp.minute * 60 + exp.second
    check('finish time has idle+countdown (35 s) deducted',
          abs(end_secs - exp_secs) <= 1)
    check('minutes measured up to the deducted end',
          new_evs and new_evs[0]['minutes'] == 9
          and new_evs[0]['kind'] == 'session')
    check('timer gone after finalize',
          'Meditation' not in bubble.timers
          and 'Meditation' not in bubble.pending_auto_stops)

    # manual stop mid-countdown finalizes immediately (no countdown wait)
    bubble.on_square_clicked(bubble.squares[0])       # start again
    bubble.request_auto_stop('Meditation')
    bubble.on_square_clicked(bubble.squares[0])       # manual stop
    check('manual stop during the countdown bypasses the debounce',
          'Meditation' not in bubble.timers
          and 'Meditation' not in bubble.pending_auto_stops
          and 'Meditation' not in bubble._grace_timers)

    # pending stops survive a restart via state.json
    bubble.on_square_clicked(bubble.squares[0])       # start once more
    bubble.request_auto_stop('Meditation')
    bubble._save_state()
    with open(widget_mod.STATE_FILE) as f:
        saved = json.load(f)
    check('pending stop persisted to state.json',
          'Meditation' in (saved.get('pending_stops') or {}))
    check('pending stop carries deadline + deduct',
          isinstance((saved.get('pending_stops') or {}).get('Meditation'), dict)
          and 'deadline' in saved['pending_stops']['Meditation']
          and saved['pending_stops']['Meditation']['deduct'] == 35)
    bubble._finalize_auto_stop('Meditation')          # leave state clean

    # A chip (auto toggle): rendered middle-right on mapped squares,
    # clicks routed through the app callback the bubble exposes
    sq = bubble.squares[0]
    sq.set_auto_state(True)
    sq._render_body()
    check('idle A chip rides the outer rim, middle-right',
          sq._auto_rect is not None
          and abs(sq._auto_rect.center().y() - sq.height() // 2) <= 1
          and sq._auto_rect.center().x() > sq.width() // 2
          and sq._auto_rect.right() == sq.width() - 1)

    # running square: the A chip matches the ✕ / ✎ ornaments — same
    # size, their exact x, vertically centered between the two of them
    bubble.start_timer('Meditation')
    sq._render_body()
    check('A chip aligns with the ✕/✎ chips (size, x, centered between)',
          sq._auto_rect is not None and sq._x_rect is not None
          and sq._edit_rect is not None
          and sq._auto_rect.width() == sq._x_rect.width()
          and sq._auto_rect.x() == sq._x_rect.x()
          and sq._auto_rect.center().y()
          == (sq._x_rect.center().y() + sq._edit_rect.center().y()) // 2)
    bubble.cancel_timer('Meditation', flash=False)
    sq.set_auto_state(None)
    sq._render_body()
    check('A chip hidden when the habit has no auto mapping',
          sq._auto_rect is None)
    toggled = []
    bubble.auto_toggle = toggled.append
    bubble.toggle_auto('Meditation')
    bubble.auto_toggle = None
    check('A-chip clicks route to the app callback',
          toggled == ['Meditation'])

    # core chips: with 2+ timers, 2+ of them auto-mapped, and 2+
    # pending countdowns, the circle carries ✕/← plus an A (arm/pause
    # all) and a # (dismiss every countdown) chip
    bubble.start_timer('Meditation')
    bubble.start_timer('Reading')
    bubble.auto_state_provider = lambda h: (
        True if h in ('Meditation', 'Reading') else None)
    badges = bubble.core.badge_rects()
    check('core shows ✕/← with 2+ timers',
          badges['x'] is not None and badges['back'] is not None)
    check('core A chip appears when 2+ running timers are auto-mapped',
          badges['auto'] is not None and badges['auto_on'] is True)
    check('core # chip hidden until 2+ countdowns pend',
          badges['count'] is None)
    bubble.request_auto_stop('Meditation')
    bubble.request_auto_stop('Reading')
    badges = bubble.core.badge_rects()
    check('core # chip appears when 2+ countdowns pend',
          badges['count'] is not None)
    all_toggled = []
    bubble.auto_toggle_all = lambda: all_toggled.append('all')
    bubble.toggle_auto_all()
    bubble.cancel_all_pending_stops()
    bubble.auto_toggle_all = None
    check('core A chip routes to the app callback', all_toggled == ['all'])
    check('core # chip dismisses every countdown',
          not bubble.pending_auto_stops
          and 'Meditation' in bubble.timers
          and 'Reading' in bubble.timers)
    bubble.cancel_timer('Meditation', flash=False)
    bubble.cancel_timer('Reading', flash=False)
    bubble.auto_state_provider = None

    # drain the queue like the phone so section [3] starts from the
    # same clean state the original flow had (pending/flash squares
    # are deliberately kept out of the black hole)
    evs = sync.pending_events()
    post_acks_like_phone([e['id'] for e in evs])
    bubble._poll_acks()
    bubble.squares[0].acked_flash_until = 0.0

    # ── ring layout + backdate (right-click menu) ──────────────────────
    print('[3] ring layout + backdate')
    from pc_bubble_widget import (REST_R, TUCK_R, SQUARE_D,
                                  SQUARE_D_RUN_W, RUN_GAP, run_radius,
                                  window_side)

    bubble._near = False
    bubble._apply_layout_now()
    check('idle squares tuck in when mouse away',
          all(abs(s._radius - TUCK_R) < 0.5 for s in bubble.squares))
    check('window sized to spread ring / grown-circle running squares',
          bubble.width() == window_side(bubble._spread_r))

    bubble.on_square_clicked(bubble.squares[0])       # start Meditation
    bubble._apply_layout_now()
    check('running square sits a sliver off the circle rim',
          abs(bubble.squares[0]._radius
              - run_radius(1, bubble.squares[0]._angle)) < 0.5)
    check('idle squares stay tucked',
          all(abs(s._radius - TUCK_R) < 0.5 for s in bubble.squares[1:]))

    bubble._near = True
    bubble._apply_layout_now()
    check('mouse near spreads every square out (running: never under the rim)',
          all(abs(s._radius - (max(bubble._spread_r + RUN_GAP,
                                   run_radius(1, s._angle))
                               if s.running else bubble._spread_r)) < 0.5
              for s in bubble.squares))
    bubble._near = False

    before = bubble.elapsed_for('Meditation')
    check('backdate_timer pulls the start 1 min back',
          bubble.backdate_timer('Meditation', 1))
    check('backdate adds ~60 s to elapsed',
          55 <= bubble.elapsed_for('Meditation') - before <= 65)
    check('backdate refuses idle habit',
          not bubble.backdate_timer('Reading', 1))
    bubble.on_square_clicked(bubble.squares[0])       # stop → event queued

    # ── corner chips + the core's all-timers chips ─────────────────────
    print('[3b] corner chips + core chips')
    bubble.on_square_clicked(bubble.squares[0])       # Meditation running
    sq = bubble.squares[0]
    check('running square widget carries the chip margin',
          sq.width() == SQUARE_D_RUN_W)
    sq._render_body()          # populates the chip hit rects
    check('✕ + ← + ✎ chip hit rects present while running',
          sq._x_rect is not None and sq._back_rect is not None
          and sq._edit_rect is not None)
    check('core hides its chips with a single timer',
          all(r is None for r in bubble.core.badge_rects().values()))
    other = bubble.squares[1]
    bubble.on_square_clicked(other)                   # second timer
    names = ('Meditation', other.habit_name)
    badges = bubble.core.badge_rects()
    check('core shows ✕ + ← chips with 2+ timers',
          badges['x'] is not None and badges['back'] is not None)
    bubble._apply_layout_now()
    check('with 2+ timers every running square clears the grown rim',
          all(abs(s._radius - run_radius(2, s._angle)) < 0.5
              for s in bubble.squares if s.running))
    before = [bubble.elapsed_for(n) for n in names]
    bubble.backdate_all_timers(1)
    check('core ← backdates every running timer',
          all(55 <= b - a <= 65 for a, b in
              zip(before, [bubble.elapsed_for(n) for n in names])))
    bubble.cancel_all_timers()
    check('core ✕ discards every running timer',
          not bubble.timers and all(not s.running for s in bubble.squares))

    # ── hover enter/leave drives the spread (Wayland-safe) ─────────────
    print('[4] hover enter/leave spread')
    bubble.show()                                    # visible → proximity live
    bubble._near = False
    bubble._apply_layout_now()
    bubble._hover_entered(bubble.squares[1])
    check('entering a square spreads the ring', bubble._near)
    bubble._apply_layout_now()
    check('spread radius applied on hover',
          all(abs(s._radius - bubble._spread_r) < 0.5 for s in bubble.squares))

    bubble._pin_spread = True
    bubble._hover_left(bubble.squares[1])
    check('pinned (menu open) keeps the ring spread', bubble._near)
    bubble._pin_spread = False
    bubble._hover_left(bubble.squares[1])            # nothing hovered → debounce
    loop = QEventLoop()
    QTimer.singleShot(400, loop.quit)
    loop.exec_()
    check('leaving the widget contracts the ring (Wayland path)',
          not bubble._near)
    bubble._apply_layout_now()
    check('idle squares tucked again (pending square stays out)',
          all(abs(s._radius - TUCK_R) < 0.5 for s in bubble.squares
              if not (s.running or s.pending
                      or time.time() < s.acked_flash_until))
          and any(s.pending > 0 and abs(s._radius - REST_R) < 0.5
                  for s in bubble.squares))

    # ── stop-and-edit popup ────────────────────────────────────────────
    print('[4b] stop-and-edit popup')
    from PyQt5.QtCore import QDateTime, Qt
    from PyQt5.QtWidgets import QPushButton

    bubble.start_timer('Meditation')
    sess = datetime.now() - timedelta(minutes=12)
    bubble.timers['Meditation'] = sess
    dlg = widget_mod.StopEditDialog('Meditation', sess, bubble)
    flags = dlg.windowFlags()
    check('popup shares the bubble\'s bypass + stays-on-top flags '
          '(can never sink behind the widget)',
          bool(flags & Qt.FramelessWindowHint)
          and bool(flags & Qt.WindowStaysOnTopHint)
          and bool(flags & Qt.X11BypassWindowManagerHint))
    check('popup paints its own panel (translucent, no window chrome)',
          dlg.testAttribute(Qt.WA_TranslucentBackground))
    bubble.move(100, 20)                    # deterministic placement (the
    dlg.position_below(bubble)              # offscreen screen is only 600 px
    dgeo, bgeo = dlg.frameGeometry(), bubble.frameGeometry()
    check('popup parks below the widget, centered on it',
          dgeo.top() >= bgeo.bottom()
          and abs(dgeo.center().x() - bgeo.center().x()) <= 1)
    check('popup stays fully on the screen',
          QApplication.primaryScreen().availableGeometry().contains(dgeo))

    end0 = dlg.end_edit.dateTime()
    dlg.findChild(QPushButton, 'end_up').click()
    check('▲ steps the end time one minute forward',
          dlg.end_edit.dateTime() == end0.addSecs(60))
    dlg.findChild(QPushButton, 'end_down').click()
    check('▼ steps it one minute back',
          dlg.end_edit.dateTime() == end0)
    check('fields show time only — the timer is always today',
          dlg.start_edit.displayFormat() == 'HH:mm'
          and not dlg.start_edit.calendarPopup())
    # hour rollover: park the start at 00:01 so the end's minimum
    # allows any later time today, then step 10:59 over the hour
    dlg.start_edit.setDateTime(
        QDateTime(datetime.now().replace(hour=0, minute=1,
                                          second=0, microsecond=0)))
    base = QDateTime(datetime.now().replace(hour=10, minute=59,
                                            second=0, microsecond=0))
    dlg.end_edit.setDateTime(base)
    dlg.findChild(QPushButton, 'end_up').click()
    check('▲ rolls minutes over the hour (10:59 → 11:00)',
          dlg.end_edit.dateTime() == base.addSecs(60))
    for _ in range(15):                     # start walks past the end…
        dlg.findChild(QPushButton, 'start_up').click()
    check('start stepping past the end drags the end along (session order)',
          dlg.end_edit.dateTime() >= dlg.start_edit.dateTime())
    dlg.start_edit.setDateTime(
        QDateTime(datetime.now() - timedelta(hours=2)))
    check('times stay fully editable by typing (field not read-only)',
          not dlg.start_edit.isReadOnly()
          and abs((dlg.start_time()
                   - (datetime.now() - timedelta(hours=2))).total_seconds())
          < 1)
    dlg.reject()
    check('cancel leaves the timer running',
          'Meditation' in bubble.timers)
    bubble.cancel_timer('Meditation', flash=False)

    # ── square click vs drag ───────────────────────────────────────────
    print('[5] square click vs drag')
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtCore import QEvent, QPointF, Qt

    sq = bubble.squares[2]                          # Stretch (idle)

    def mouse_ev(ev_type, button, buttons, gpos):
        return QMouseEvent(ev_type, QPointF(23, 23), gpos,
                           button, buttons, Qt.NoModifier)

    gp = QPointF(500, 500)
    sq.mousePressEvent(mouse_ev(QEvent.MouseButtonPress, Qt.LeftButton,
                                Qt.LeftButton, gp))
    sq.mouseReleaseEvent(mouse_ev(QEvent.MouseButtonRelease, Qt.LeftButton,
                                  Qt.NoButton, gp))
    check('plain square click toggles its timer', 'Stretch' in bubble.timers)
    bubble.on_square_clicked(sq)                    # stop → tap event queued

    sq.mousePressEvent(mouse_ev(QEvent.MouseButtonPress, Qt.LeftButton,
                                Qt.LeftButton, gp))
    sq.mouseMoveEvent(mouse_ev(QEvent.MouseMove, Qt.NoButton,
                               Qt.LeftButton, QPointF(700, 700)))
    check('drag past threshold starts a widget drag',
          bubble._drag_offset is not None)
    sq.mouseReleaseEvent(mouse_ev(QEvent.MouseButtonRelease, Qt.LeftButton,
                                  Qt.NoButton, QPointF(700, 700)))
    check('release ends the drag', bubble._drag_offset is None)
    check('drag does not toggle the timer', 'Stretch' not in bubble.timers)

    # ── center circle click vs drag (stop-all) ─────────────────────────
    print('[5b] center circle click vs drag')
    c = bubble._center()

    def bub_ev(ev_type, button, buttons, gpos):
        return QMouseEvent(ev_type, QPointF(c.x(), c.y()), gpos,
                           button, buttons, Qt.NoModifier)

    bubble.start_timer('Meditation')
    bubble.start_timer('Reading')
    check('two timers run for the circle tests', len(bubble.timers) == 2)
    # press on the circle: nothing may fire yet — only a quick click
    # (release without wandering) stops the timers
    bubble.mousePressEvent(bub_ev(QEvent.MouseButtonPress, Qt.LeftButton,
                                  Qt.LeftButton, gp))
    check('circle press does not stop the timers yet',
          len(bubble.timers) == 2
          and bubble._pending_core_action is not None)
    bubble.mouseReleaseEvent(bub_ev(QEvent.MouseButtonRelease, Qt.LeftButton,
                                    Qt.NoButton, gp))
    check('circle click (press + release) stops every timer',
          len(bubble.timers) == 0)
    # press again, then drag past the threshold: the widget moves and
    # the stop-all must NOT fire on release
    bubble.start_timer('Meditation')
    bubble.start_timer('Reading')
    bubble.mousePressEvent(bub_ev(QEvent.MouseButtonPress, Qt.LeftButton,
                                  Qt.LeftButton, gp))
    bubble.mouseMoveEvent(QMouseEvent(QEvent.MouseMove,
                                      QPointF(c.x() + 30, c.y()),
                                      QPointF(700, 700),
                                      Qt.NoButton, Qt.LeftButton,
                                      Qt.NoModifier))
    check('circle drag cancels the pending stop-all',
          bubble._pending_core_action is None
          and bubble._drag_offset is not None)
    bubble.mouseReleaseEvent(bub_ev(QEvent.MouseButtonRelease, Qt.LeftButton,
                                    Qt.NoButton, QPointF(700, 700)))
    check('circle drag moves the widget, never stops the timers',
          len(bubble.timers) == 2 and bubble._drag_offset is None)
    bubble.cancel_timer('Meditation')
    bubble.cancel_timer('Reading')

    # ── center circle on the Wayland (compositor-move) path ─────────────
    # _begin_system_move() succeeds there; the old code fired the armed
    # action on PRESS because the compositor grab eats the release —
    # so a press-then-drag stopped every timer. The drag must now be
    # recognised from move events BEFORE any system move is started.
    print('[5c] circle click vs drag on the compositor-move path')
    bubble.start_timer('Meditation')
    bubble.start_timer('Reading')
    real_sysmove = bubble._begin_system_move
    bubble._begin_system_move = lambda: True
    try:
        bubble.mousePressEvent(bub_ev(QEvent.MouseButtonPress, Qt.LeftButton,
                                      Qt.LeftButton, gp))
        check('Wayland-path press does not stop the timers yet',
              len(bubble.timers) == 2
              and bubble._pending_core_action is not None)
        bubble.mouseMoveEvent(QMouseEvent(QEvent.MouseMove,
                                          QPointF(c.x() + 30, c.y()),
                                          QPointF(700, 700),
                                          Qt.NoButton, Qt.LeftButton,
                                          Qt.NoModifier))
        check('Wayland-path drag cancels the pending stop-all',
              bubble._pending_core_action is None
              and bubble._drag_offset is None)   # compositor owns the move
        bubble.mouseReleaseEvent(bub_ev(QEvent.MouseButtonRelease,
                                        Qt.LeftButton, Qt.NoButton, gp))
        check('Wayland-path drag never stops the timers',
              len(bubble.timers) == 2)
        # a quick click (no wandering) must still stop every timer
        bubble.mousePressEvent(bub_ev(QEvent.MouseButtonPress, Qt.LeftButton,
                                      Qt.LeftButton, gp))
        bubble.mouseReleaseEvent(bub_ev(QEvent.MouseButtonRelease,
                                        Qt.LeftButton, Qt.NoButton, gp))
        check('Wayland-path quick click stops every timer',
              len(bubble.timers) == 0)
    finally:
        bubble._begin_system_move = real_sysmove

    # ── stats module + center-bubble tooltip ───────────────────────────
    print('[6] stats + bubble tooltip')
    from pc_widget_stats import HabitStats as Stats

    s = Stats(tmp_db)
    s.refresh()
    check('habit_today reads the db',
          s.habit_today('Meditation') == 5 and s.habit_today('Reading') == 2)
    check('unknown habit → 0', s.habit_today('Nope') == 0)
    check('minutes slot read for minutes-primary habits',
          s.habit_minutes_today('Meditation') == 150
          and s.habit_minutes_today('Reading') == 0
          and s.habit_minutes_today('Nope') == 0)
    check('summary shows today total', s.summary_lines()[0] == 'today: 7 pts')
    check('missing db → empty summary',
          Stats('/nonexistent/habitsdb.json').summary_lines() == [])

    lines = bubble.tooltip_lines()
    check('bubble tooltip shows today total',
          'today: 7 pts' in lines)
    check('bubble tooltip shows averages',
          any('week avg:' in l for l in lines)
          and any('month avg:' in l for l in lines))

    # custom per-widget tooltips: each square its own message, center bubble
    # the summary — QToolTip popups shown at the cursor (platform-placed,
    # Wayland-safe). The display seam records (target, text) calls.
    def wait(ms=700):
        l = QEventLoop()
        QTimer.singleShot(ms, l.quit)
        l.exec_()

    shown = []
    orig_show, orig_hide = (widget_mod.show_tip_text,
                            widget_mod.hide_tip_text)
    widget_mod.show_tip_text = lambda pos, text, target: shown.append(
        (target, text))
    widget_mod.hide_tip_text = lambda: shown.clear()

    # _show_tooltip resolves the target from QCursor.pos() at display
    # time — pin it far outside so the offscreen platform's default
    # position can't accidentally sit on some square
    orig_qcursor = widget_mod.QCursor

    class PinnedCursor:
        @staticmethod
        def pos():
            return widget_mod.QPoint(-10000, -10000)

    widget_mod.QCursor = PinnedCursor

    bubble._hover_entered(bubble.squares[0])
    bubble.request_tooltip(bubble.squares[0])
    check('tooltip request arms the show timer', bubble._tip_timer.isActive())
    wait()
    check('square hover shows its own message at the cursor',
          bool(shown) and shown[-1][0] is bubble.squares[0]
          and 'Meditation' in shown[-1][1]
          and 'today: 150 min' in shown[-1][1])
    bubble._hover_left(bubble.squares[0])
    check('leaving the square hides the tooltip', not shown)

    # display-time retargeting: the container's Enter can arrive AFTER
    # a square's (stealing _tip_target), and a square gliding under a
    # stationary cursor while the ring spreads never gets an Enter at
    # all — whichever square is geometrically under the cursor must win
    bubble._hover_entered(bubble)          # spread the ring first…
    bubble._apply_layout_now()             # …and snap the squares out
    over_sq = bubble.mapToGlobal(bubble.squares[0].geometry().center())

    class OverSquareCursor:
        @staticmethod
        def pos():
            return over_sq

    widget_mod.QCursor = OverSquareCursor
    bubble.request_tooltip(bubble)         # container wins the race…
    wait()
    check('square under the cursor outranks the container tip',
          bool(shown) and shown[-1][0] is bubble.squares[0]
          and 'Meditation' in shown[-1][1])
    widget_mod.QCursor = PinnedCursor
    bubble._hover_left(bubble)

    bubble._hover_entered(bubble)
    bubble.request_tooltip(bubble)
    wait()
    check('center bubble shows the summary message',
          bool(shown) and shown[-1][0] is bubble
          and 'Tail' in shown[-1][1]
          and 'today: 7 pts' in shown[-1][1])
    bubble._hover_left(bubble)
    check('leaving the bubble hides the tooltip', not shown)
    widget_mod.show_tip_text, widget_mod.hide_tip_text = orig_show, orig_hide
    widget_mod.QCursor = orig_qcursor

    # ── black-hole collapse + Android tier colours ──────────────────────
    print('[7] black-hole collapse + habit colours')
    from pc_bubble_widget import BUBBLE_D
    from pc_widget_stats import habit_style as hstyle

    check('style ladder matches the phone app (0-5 solid)',
          hstyle(0)[0] == '#3D1515' and hstyle(1)[0] == '#7A3800'
          and hstyle(2)[0] == '#1A4020' and hstyle(5)[0] == '#B8B000')
    check('style ladder matches the phone app (6+ glass + borders)',
          hstyle(6) == ('#D0D0E0', None, None, None)
          and hstyle(7)[1] == '#CC3333' and hstyle(12)[1] == '#DDCC00'
          and hstyle(13) == ('#D0D0E0', None, '#CC3333', '#CC3333')
          and hstyle(49) == ('#D0D0E0', None, '#DDCC00', '#DDCC00'))
    check('squares pick up their habit style (Meditation today=5)',
          bubble.squares[0]._today_style()[0] == '#B8B000')

    # ── effective points (what the phone's buttons/stats actually show) ─
    from pc_widget_stats import apply_divider

    check('apply_divider mirrors the phone (round, min 1)',
          apply_divider(28, 30) == 1 and apply_divider(0, 30) == 0
          and apply_divider(1, 30) == 1 and apply_divider(45, 30) == 2
          and apply_divider(7, 1) == 7)

    # minutes-primary habit: minutes/30 → 2 pts; plain habits keep raw
    tmp_db2 = os.path.join(tempfile.gettempdir(),
                           'pc_widget_smoke_habitsdb2.json')
    with open(tmp_db2, 'w') as f:
        json.dump({'Stretch': {date.today().isoformat(): 3},
                   'minutes:Stretch': {date.today().isoformat(): 70},
                   'Drew': {date.today().isoformat(): 1},
                   'Writing': {date.today().isoformat(): 0}}, f)
    s2 = Stats(tmp_db2)
    s2.set_point_config([{'name': 'Stretch', 'minutes_primary': True,
                          'divider': 30}])
    s2.refresh()
    check('minutes-primary habit scores minutes/divider (70/30 → 2)',
          s2.habit_effective('Stretch') == 2)
    check('plain habits keep their raw count (1 → 1, 0 → 0)',
          s2.habit_effective('Drew') == 1 and s2.habit_effective('Writing') == 0)
    check('day totals sum effective points, not raw minutes',
          s2.summary_lines()[0] == 'today: 3 pts')

    # minutes-primary with minutes logged: minutes/divider (150/30 → 5)
    check('widget Meditation (150 min / 30) → 5 pts',
          bubble.stats.habit_effective('Meditation') == 5)

    # minutes-primary with zero minutes falls back to the session count
    s_fb = Stats(tmp_db)
    s_fb.set_point_config([{'name': 'Meditation', 'minutes_primary': True}])
    s_fb.refresh()
    s_fb._slot_days.pop('minutes:Meditation')   # simulate a 0-minute day
    check('zero minutes → session count stands in (5 sessions → 5)',
          s_fb.habit_effective('Meditation') == 5)

    # point config also comes from a tail backup's settings block:
    # dividers, minutes-primary flags, inverted-binary habits
    tmp_bk = os.path.join(tempfile.gettempdir(),
                          'pc_widget_smoke_backup.json')
    with open(tmp_bk, 'w') as f:
        json.dump({'settings': {
            'habitDividers': {'Pushups': 30},
            'widgetTimerMinutesPrimary': ['Stretch2'],
            'invertedBinaryHabits': ['Coffee'],
            'noPointsHabits': ['Chess'],
        }}, f)
    stats_mod.BACKUP_GLOBS = tmp_bk
    tmp_db3 = os.path.join(tempfile.gettempdir(),
                           'pc_widget_smoke_habitsdb3.json')
    with open(tmp_db3, 'w') as f:
        json.dump({'Pushups': {date.today().isoformat(): 60},
                   'Stretch2': {date.today().isoformat(): 2},
                   'minutes:Stretch2': {date.today().isoformat(): 45},
                   'Coffee': {date.today().isoformat(): 0},
                   'Chess': {date.today().isoformat(): 7}}, f)
    s3 = Stats(tmp_db3)
    s3.refresh()
    check('backup habitDividers divide raw counts (60/30 → 2)',
          s3.habit_effective('Pushups') == 2)
    check('backup minutes-primary flags drive minutes scoring (45/30 → 2)',
          s3.habit_effective('Stretch2') == 2)
    check('inverted-binary habits score 1 when not done',
          s3.habit_effective('Coffee') == 1)
    check('noPointsHabits score nothing (Chess raw 7 → 0)',
          s3.habit_effective('Chess') == 0)
    check('day totals use the backup point config (2+2+1 → 5)',
          s3.summary_lines()[0] == 'today: 5 pts')

    # the same inputs from the bridge config override the (stale) backup
    s3.set_point_config([
        {'name': 'Pushups', 'divider': 20},             # backup said 30
        {'name': 'Coffee', 'inverted_binary': False},   # backup said inverted
        {'name': 'Chess', 'no_points': False},          # backup said noPoints
    ])
    s3.refresh()
    check('config divider beats the backup (60/20 → 3)',
          s3.habit_effective('Pushups') == 3)
    check('config un-inverts a backup habit (Coffee raw 0 → 0)',
          s3.habit_effective('Coffee') == 0)
    check('config re-points a noPoints habit (Chess raw 7 → 7)',
          s3.habit_effective('Chess') == 7)
    check('absent config fields keep the backup answer (Stretch2 45/30 → 2)',
          s3.habit_effective('Stretch2') == 2)
    stats_mod.BACKUP_GLOBS = os.path.join(tempfile.gettempdir(),
                                          'pc_widget_smoke_no_bk_*.json')

    check('center circle is a child above the squares',
          bubble.core.parent() is bubble
          and bubble.children().index(bubble.core)
          > max(bubble.children().index(s) for s in bubble.squares))
    check('core is transparent for mouse events',
          bubble.core.testAttribute(Qt.WA_TransparentForMouseEvents))
    check('tail icon fills the circle to its inner edge',
          bubble.core.tail_pm.width() == BUBBLE_D - 4
          and bubble.core.tail_pm.height() == BUBBLE_D - 4)

    bubble._near = False
    for s in bubble.squares:      # strip indicator state first…
        s.pending = 0
        s.acked_flash_until = 0.0
    bubble._apply_layout_now()
    check('idle squares collapse fully behind the bubble',
          all(s._tuck_progress() > 0.99 for s in bubble.squares))
    med = next(s for s in bubble.squares if s.habit_name == 'Meditation')
    med.pending = 1              # …then prove indicators keep squares out
    bubble._apply_layout_now()
    check('pending square stays out of the black hole',
          med._radius >= REST_R - 0.5)
    med.pending = 0
    med.acked_flash_until = time.time() + 5.0
    bubble._apply_layout_now()
    check('acked-flash square stays out too',
          med._radius >= REST_R - 0.5)
    med.acked_flash_until = 0.0
    bubble._apply_layout_now()
    check('tucked squares reach well behind the circle',
          TUCK_R + SQUARE_D // 2 - BUBBLE_D // 2 > SQUARE_D // 3)
    body = bubble.squares[0]._render_body()
    check('square body renders offscreen for the warp',
          body.width() == bubble.squares[0].width()
          and body.height() == bubble.squares[0].height())

    bubble._near = True
    bubble._apply_layout_now()
    check('spread squares lose the pinch entirely',
          all(s._tuck_progress() == 0.0 for s in bubble.squares))
    bubble._near = False
    bubble._apply_layout_now()

    # bridge down → widget keeps state instead of clearing
    server.shutdown()
    time.sleep(0.2)
    check('bridge down: load_config → None (keep squares)',
          sync.load_config() is None and len(bubble.squares) == 3)
    check('bridge down: pending_events → None (keep badges)',
          sync.pending_events() is None)
    check('bridge down: append_event → None (flash shows failure)',
          sync.append_event('Reading', kind='tap') is None)

    # ── offline backlog: timer data is never lost ──────────────────────
    print('[7b] offline backlog replay')
    bubble.on_square_clicked(bubble.squares[1])   # start Reading
    bubble.timers['Reading'] = datetime.now() - timedelta(minutes=7)
    bubble.on_square_clicked(bubble.squares[1])   # stop — bridge is down
    backlog = history.failed_entries()
    check('stop while bridge down → failed backlog entry',
          len(backlog) == 1 and backlog[0]['habit'] == 'Reading'
          and backlog[0]['status'] == 'failed'
          and backlog[0]['minutes'] == 7
          and backlog[0]['kind'] == 'session')
    check('replay flag armed while bridge down', bubble._replay_pending)

    # edit the entry while still offline — the replay must carry the
    # EDITED values (nothing was ever sent, so no correction needed)
    ed_start = datetime.now() - timedelta(minutes=9)
    history.update_entry(backlog[0]['id'], ed_start,
                         ed_start + timedelta(minutes=9), 9)

    # bridge comes back → the next ack poll flushes the backlog
    server, base_url = start_fake_bridge()
    BRIDGE_PORT = server.server_address[1]
    os.environ['PC_WIDGET_BRIDGE_URL'] = base_url
    post_acks_like_phone([e['id'] for e in sync.pending_events()])  # leftovers
    bubble._poll_acks()
    check('backlog flushed once the bridge answers',
          not history.failed_entries() and not bubble._replay_pending)
    evs = sync.pending_events()
    check('replayed event carries the edited values',
          len(evs) == 1 and evs[0]['habit'] == 'Reading'
          and evs[0]['minutes'] == 9
          and evs[0]['start'] == ed_start.strftime('%H:%M:%S'))
    entry = history.find_entry(evs[0]['id']) if evs else None
    check('history entry flipped to sent under the bridge id',
          entry is not None and entry['status'] == 'sent'
          and 'correction' not in entry and 'replayed_at' in entry)
    check('pending badge shows the replayed event',
          bubble.pending_by_habit.get('Reading') == 1)
    post_acks_like_phone([e['id'] for e in sync.pending_events()])
    bubble._poll_acks()
    check('phone ack clears the replayed badge',
          bubble.pending_by_habit.get('Reading', 0) == 0)

    # unsent entries outlive KEEP_DAYS (prune keeps the backlog)
    old_day = (datetime.now() - timedelta(
        days=history.KEEP_DAYS + 2)).strftime('%Y-%m-%d')
    data = {'days': {
        old_day: [{'id': 'local-old1', 'status': 'failed',
                   'habit': 'Reading', 'kind': 'tap',
                   'start': old_day + 'T10:00:00',
                   'end': old_day + 'T10:00:00', 'minutes': 0,
                   'queued_at': old_day + 'T10:00:00'},
                  {'id': 'pc-old2', 'status': 'sent',
                   'habit': 'Reading', 'kind': 'tap',
                   'start': old_day + 'T11:00:00',
                   'end': old_day + 'T11:00:00', 'minutes': 0,
                   'queued_at': old_day + 'T11:00:00'}],
    }}
    history._prune(data)
    check('prune keeps unsent entries past KEEP_DAYS, drops sent ones',
          list(data['days']) == [old_day]
          and [e['id'] for e in data['days'][old_day]] == ['local-old1'])
    check('mark_sent refuses unknown/already-sent ids',
          not history.mark_sent('pc-old2', 'x')
          and not history.mark_sent('nope', 'x'))

    # ── auto-detect start rule (a real press inside the window) ────────
    print('[8] auto-detect start rule')
    import struct as _struct
    from auto_detect import (AutoDetectController, _FocusTracker,
                             _buffer_times, MappingRule, rules_from_json)

    class FakeBackend:
        def __init__(self):
            self.active_class = None
            self.active_minimized = False
            self.focus = _FocusTracker()

    class FakeInput:
        def __init__(self):
            self.available = True
            self.last_activity = 0.0
            self.last_key = 0.0
            self.device_count = 0

        def idle_seconds(self):
            return time.monotonic() - self.last_activity

    running = set()
    ctrl = AutoDetectController(
        is_running=lambda h: h in running,
        on_start=lambda h: running.add(h),
        on_stop=lambda h: running.discard(h),
        on_info=lambda msg: None,
        habits_provider=lambda: {'Meditation'},
    )
    # the real config was loaded at construction — replace BOTH the
    # triggers and the paused set so this test is hermetic (a real
    # config with paused habits leaked into the persisted auto_disabled
    # list below)
    ctrl._mappings = {'Meditation': [MappingRule('code')]}
    ctrl._auto_disabled = set()
    ctrl._idle_seconds = 15      # don't let the real config skew the test
    ctrl._backend = FakeBackend()
    ctrl._input = FakeInput()

    # taskbar/alt-tab raise: the press that raised the window is
    # KERNEL-stamped a few ms before the activation reaches us (the
    # old read-time stamping made this a scheduler race — whenever the
    # DBus signal was processed first, the raising press counted as a
    # press INSIDE the window and auto-started on a mere toggle), and
    # mouse movement afterwards is not a press
    ctrl._backend.active_class = 'code'
    ctrl._backend.focus.update('code', False, 'main.py — code')
    ctrl._input.last_key = time.monotonic() - 0.02  # the raising click
    ctrl._input.last_activity = time.monotonic() - 0.5  # mouse moving now
    ctrl._tick()
    check('taskbar click / alt-tab raise does NOT auto-start',
          'Meditation' not in running)

    # cycling between two windows of the SAME class (same taskbar icon)
    # re-arms the rule: the cycling clicks predate the last switch
    ctrl._backend.focus.update('code', False, 'other.py — code')
    ctrl._tick()
    check('cycling same-class windows does NOT auto-start',
          'Meditation' not in running)

    # a keystroke landing inside the focused window starts it (typing
    # is the ONLY trigger — clicks were demoted to non-triggering
    # activity: the second click of a double-click maximize or a
    # submit click that re-focuses the mapped window behind a dialog
    # land legitimately after activation, so no rule could tell a
    # "working" click from a "managing windows" click)
    ctrl._backend.focus.changed_at = time.monotonic() - 5
    ctrl._input.last_key = time.monotonic() - 1
    ctrl._tick()
    check('typing inside the window auto-starts',
          'Meditation' in running)

    # switching away still auto-stops
    ctrl._backend.active_class = 'browser'
    ctrl._backend.focus.update('browser', False, 'web')
    ctrl._tick()
    check('leaving the window auto-stops', 'Meditation' not in running)

    # v3 regression — the caption race: a window renaming itself (dirty
    # marker ●, tab switch, AI edits) must NOT re-arm the "press inside
    # the window" rule; only a real focus change may. This was the
    # "auto-start works sometimes but not always" bug: editors rename
    # their window constantly and each rename used to eat the last press.
    from auto_detect import HAVE_QTDBUS
    ctrl._backend.active_class = 'code'
    ctrl._backend.active_caption = 'main.py — code'
    ctrl._backend.focus.update('code', False, 'main.py — code')
    ctrl._backend.focus.changed_at = time.monotonic() - 5
    ctrl._input.last_key = time.monotonic()        # press inside…
    ctrl._input.last_activity = time.monotonic()
    # …then the window renames itself AFTER the press; the v3 backend
    # refreshes only the caption the rules match against
    ctrl._backend.active_caption = '● main.py — code'
    ctrl._tick()
    check('caption rename after the press still auto-starts (v3 race fix)',
          'Meditation' in running)
    # leave the window → the controller auto-stops (and re-primed for
    # the next start; never bypass it by editing `running` directly)
    ctrl._backend.active_class = 'browser'
    ctrl._backend.focus.update('browser', False, 'web')
    ctrl._tick()
    check('v3: leaving the window still auto-stops',
          'Meditation' not in running)
    # back in the code window: the (re)activation re-arms the press
    # rule — the earlier press predates the focus change, no instant
    # start (this is the anti-alt-tab-raise guarantee, still intact)
    ctrl._backend.active_class = 'code'
    ctrl._backend.active_caption = '● main.py — code'
    ctrl._backend.focus.update('code', False, '● main.py — code', force=True)
    ctrl._input.last_activity = time.monotonic()
    ctrl._tick()
    check('real window (re)activation still re-arms the press rule',
          'Meditation' not in running)

    # ── the A chip: pause/arm auto per habit ───────────────────────────
    print('[8c] auto toggle (A chip): pause, arm, adopt manual timers')
    import auto_detect as _ad_mod
    _cfg_dir = tempfile.mkdtemp(prefix='ad-cfg-')
    _real_cfg_file, _real_cfg_dir = _ad_mod.CONFIG_FILE, _ad_mod.CONFIG_DIR
    _ad_mod.CONFIG_FILE = os.path.join(_cfg_dir, 'auto_detect.json')
    _ad_mod.CONFIG_DIR = _cfg_dir

    # pause: a focused window + real press must NOT auto-start anymore
    # (press dated NOW: it must postdate the v3 block's auto-stop)
    ctrl.set_auto_enabled('Meditation', False)
    ctrl._backend.focus.changed_at = time.monotonic() - 5
    ctrl._input.last_key = time.monotonic()
    ctrl._input.last_activity = time.monotonic()
    ctrl._tick()
    check('paused auto never auto-starts', 'Meditation' not in running)

    # arm again: the same conditions now start it
    ctrl.set_auto_enabled('Meditation', True)
    ctrl._tick()
    check('armed auto auto-starts again', 'Meditation' in running)

    # pause while WE auto-started it: leaving must NOT stop the session
    ctrl.set_auto_enabled('Meditation', False)
    ctrl._backend.active_class = 'browser'
    ctrl._backend.focus.update('browser', False, 'web')
    ctrl._tick()
    check('paused auto never auto-stops (session survives leaving)',
          'Meditation' in running)

    # arm on a running MANUAL session while AWAY from the window: the
    # session survives until the window is focused, then it is ours
    ctrl.set_auto_enabled('Meditation', True)
    check('arming a manual session waits for the window',
          'Meditation' in ctrl._adopt_pending)
    ctrl._tick()
    check('armed manual session survives while away from the window',
          'Meditation' in running)
    ctrl._backend.active_class = 'code'
    ctrl._backend.active_caption = 'main.py — code'
    ctrl._backend.focus.update('code', False, 'main.py — code')
    ctrl._input.last_activity = time.monotonic()
    ctrl._tick()
    check('focusing the window adopts the manual session as auto',
          'Meditation' in ctrl._auto_started)
    ctrl._backend.active_class = 'browser'
    ctrl._backend.focus.update('browser', False, 'web')
    ctrl._tick()
    check('leaving after adoption auto-stops', 'Meditation' not in running)

    # pause state persists to the config json
    ctrl.set_auto_enabled('Meditation', False)
    with open(_ad_mod.CONFIG_FILE) as f:
        saved_cfg = json.load(f)
    check('paused habits persist to auto_detect.json',
          saved_cfg.get('auto_disabled') == ['Meditation'])
    ctrl.set_auto_enabled('Meditation', True)
    _ad_mod.CONFIG_FILE, _ad_mod.CONFIG_DIR = _real_cfg_file, _real_cfg_dir
    # restore the code-focused window the next block (idle-countdown
    # survival) starts from
    ctrl._backend.active_class = 'code'
    ctrl._backend.active_caption = '● main.py — code'
    ctrl._backend.focus.update('code', False, '● main.py — code')

    if HAVE_QTDBUS:
        import types
        from auto_detect import _KWinBackend
        # _on_active only touches plain attributes — a bare namespace
        # stands in for the QObject, no DBus registration needed
        kb = types.SimpleNamespace(
            active_class=None, active_caption='',
            active_minimized=False, focus=_FocusTracker())
        kb.focus.update('code', False, 'main.py — code')
        kb.focus.changed_at = time.monotonic() - 5
        _KWinBackend._on_active(kb, 'code', '● main.py — code', False,
                                'caption')
        check("caption push refreshes title but doesn't re-arm press",
              kb.active_caption == '● main.py — code'
              and kb.focus.changed_at < time.monotonic() - 4)
        _KWinBackend._on_active(kb, 'code', '● main.py — code', False,
                                'activated')
        check('activation push re-arms the press requirement',
              kb.focus.changed_at >= time.monotonic() - 1)
        # v4 heartbeat: refreshes the tracked state + proves liveness
        # but must NOT re-arm the press rule (the user never left the
        # window), and stamps the watchdog's liveness bookkeeping
        kb.focus.changed_at = time.monotonic() - 5
        _KWinBackend._on_active(kb, 'code', 'other.py — code', False,
                                'heartbeat')
        check("heartbeat refreshes title but doesn't re-arm press",
              kb.active_caption == 'other.py — code'
              and kb.focus.changed_at < time.monotonic() - 4
              and kb._heartbeat_seen
              and kb.last_push_at > 0)

        # watchdog stale-push branch: once a heartbeat has been seen,
        # a push silence longer than two intervals must reinstall the
        # script even though KWin still lists it as loaded
        import auto_detect as _ad
        from PyQt5.QtDBus import QDBusMessage as _QDBusMessage
        reinstalled = []
        wd = types.SimpleNamespace(
            _heartbeat_seen=True,
            last_push_at=time.monotonic()
            - 3 * _ad.WATCH_HEARTBEAT_MS / 1000,
            _install_watch_script=lambda: reinstalled.append(True),
            _bus=types.SimpleNamespace(
                call=lambda msg, timeout: types.SimpleNamespace(
                    type=lambda: _QDBusMessage.ReplyMessage,
                    arguments=lambda: [True])))
        _KWinBackend._watchdog_tick(wd)
        check('watchdog reinstalls a silent-but-loaded script',
              bool(reinstalled))
        # …and a script that pushed moments ago must be left alone
        wd.last_push_at = time.monotonic()
        _KWinBackend._watchdog_tick(wd)
        check('watchdog leaves a freshly-pushing script alone',
              len(reinstalled) == 1)

    # idle-countdown survival: after an idle auto-stop, mere MOUSE
    # MOVEMENT (no press) must not restart the habit — the visible
    # countdown has to survive long enough for the user to click it
    ctrl._backend.focus.changed_at = time.monotonic() - 5
    ctrl._input.last_key = time.monotonic()   # fresh press, after any stop
    ctrl._input.last_activity = time.monotonic()
    ctrl._tick()
    check('press inside starts (idle-countdown setup)',
          'Meditation' in running)
    ctrl._input.last_activity = time.monotonic() - 30   # idle → stop
    ctrl._tick()
    check('idle auto-stop fires', 'Meditation' not in running)
    ctrl._input.last_activity = time.monotonic()        # mouse moves again
    ctrl._tick()
    check('mouse movement alone does NOT restart (countdown survives)',
          'Meditation' not in running)
    ctrl._input.last_key = time.monotonic()           # a real press
    ctrl._tick()
    check('a real press after the idle stop resumes the session',
          'Meditation' in running)
    # leave → controller auto-stop resets ownership for the next block
    ctrl._backend.active_class = 'browser'
    ctrl._backend.focus.update('browser', False, 'web')
    ctrl._tick()
    check('leaving after the resume still auto-stops',
          'Meditation' not in running)

    # manual-stop suppress: the stop must not be undone by the very
    # next tick of typing, but it must lift on a REAL window switch —
    # even to another window of the SAME class (another project in the
    # same editor). The old class-level lift never fired for same-app
    # switches, so auto stayed dead until a different app was focused:
    # the "stopped it, clicked around VSCode, auto never came back" bug
    from auto_detect import MANUAL_STOP_SUPPRESS_S
    ctrl._backend.active_class = 'code'
    ctrl._backend.active_caption = 'main.py — code'
    ctrl._backend.focus.update('code', False, 'main.py — code')
    ctrl._backend.focus.changed_at = time.monotonic() - 5
    ctrl._input.last_key = time.monotonic()   # fresh press, after any stop
    ctrl._input.last_activity = time.monotonic()
    ctrl._tick()
    check('press inside starts (manual-stop setup)',
          'Meditation' in running)
    ctrl.note_manual_toggle('Meditation', False)
    running.discard('Meditation')               # the widget stopped it
    ctrl._input.last_key = time.monotonic()   # typing goes on…
    ctrl._tick()
    check('manual stop holds while typing in the same window',
          'Meditation' not in running)
    # …but switching to another window of the SAME class re-arms auto
    ctrl._backend.active_caption = 'other.py — code'
    ctrl._backend.focus.update('code', False, 'other.py — code')
    ctrl._input.last_key = time.monotonic()   # press inside the new window
    ctrl._tick()
    check('same-class window switch after the stop re-arms auto',
          'Meditation' in running)
    running.discard('Meditation')
    # …and the suppress ages out: working on in the same window
    # becomes a new session once the grace has passed
    ctrl.note_manual_toggle('Meditation', False)
    running.discard('Meditation')
    stop_at, focus_at = ctrl._suppress['Meditation']
    ctrl._suppress['Meditation'] = (stop_at - MANUAL_STOP_SUPPRESS_S - 1,
                                    focus_at)
    ctrl._input.last_key = time.monotonic()
    ctrl._tick()
    check('suppress ages out after the grace period',
          'Meditation' in running)
    # leave → reset ownership for the degraded-mode block below
    ctrl._backend.active_class = 'browser'
    ctrl._backend.focus.update('browser', False, 'web')
    ctrl._tick()
    check('leaving after the manual-stop tests still auto-stops',
          'Meditation' not in running)

    # degraded mode (no input devices): focus alone drives the timer
    ctrl._input.available = False
    ctrl._backend.active_class = 'code'
    ctrl._backend.focus.update('code', False, 'main.py — code')
    ctrl._tick()
    check('no input devices: focus alone starts (degraded mode)',
          'Meditation' in running)

    # title rules: one app (class), different projects (captions) —
    # the writing VSCode project vs every other code window
    ctrl._input.available = True
    ctrl._input.last_activity = time.monotonic()
    ctrl._mappings = {'Meditation': [MappingRule(
        'code', title_exceptions=['novel'])]}
    ctrl._backend.active_caption = 'chapter3.md — novel — VSCode'
    ctrl._backend.focus.update('code', False,
                               'chapter3.md — novel — VSCode')
    ctrl._tick()
    check('except-when title blocks the trigger (writing project)',
          'Meditation' not in running)
    ctrl._backend.active_caption = 'main.py — VSCode'
    ctrl._backend.focus.update('code', False, 'main.py — VSCode')
    ctrl._backend.focus.changed_at = time.monotonic() - 5
    ctrl._input.last_key = time.monotonic()
    ctrl._tick()
    check('same class without the exception still triggers',
          'Meditation' in running)
    running.discard('Meditation')

    # only-when: the writing project is the SOLE trigger
    ctrl._mappings = {'Meditation': [MappingRule(
        'code', title_matches=['novel'])]}
    ctrl._backend.active_caption = 'main.py — VSCode'
    ctrl._backend.focus.update('code', False, 'main.py — VSCode')
    ctrl._backend.focus.changed_at = time.monotonic() - 5
    ctrl._input.last_key = time.monotonic() - 1
    ctrl._tick()
    check('only-when: other titles of the same class do not trigger',
          'Meditation' not in running)
    ctrl._backend.active_caption = 'chapter3.md — novel — VSCode'
    ctrl._backend.focus.update('code', False,
                               'chapter3.md — novel — VSCode')
    ctrl._backend.focus.changed_at = time.monotonic() - 5
    ctrl._input.last_key = time.monotonic()
    ctrl._tick()
    check('only-when: the named project alone triggers',
          'Meditation' in running)
    running.discard('Meditation')

    # persistence: legacy plain-string and rule-dict forms both load
    legacy = MappingRule.from_json('code')
    check('legacy string mapping still loads',
          legacy.window_class == 'code' and not legacy.title_matches)
    round_trip = MappingRule.from_json(
        {'class': 'code', 'title_matches': ['novel'],
         'title_exceptions': ['scratch']})
    check('rule dict round-trips through json',
          round_trip.to_json() == {'class': 'code',
                                   'title_matches': ['novel'],
                                   'title_exceptions': ['scratch']})

    # ── several triggers per habit: ANY match runs the timer, each
    # trigger with its own only-when / except-when patterns — one
    # habit following the same work across a terminal AND an editor
    # project (config patched to a temp dir: set_rules persists)
    print('[8a] multiple triggers per habit')
    _multi_cfg = tempfile.mkdtemp(prefix='ad-multi-')
    _real_cfg_file, _real_cfg_dir = _ad_mod.CONFIG_FILE, _ad_mod.CONFIG_DIR
    _ad_mod.CONFIG_FILE = os.path.join(_multi_cfg, 'auto_detect.json')
    _ad_mod.CONFIG_DIR = _multi_cfg
    try:
        # the previous block cleared `running` by hand while the
        # controller still owned the session — leave the window so it
        # auto-stops and ownership resets (never bypass it by editing
        # `running` or `_auto_started` directly)
        ctrl._backend.active_class = 'browser'
        ctrl._backend.active_caption = 'web'
        ctrl._backend.focus.update('browser', False, 'web')
        ctrl._tick()
        check('leaving the window before the multi-trigger block auto-stops',
              'Meditation' not in running
              and 'Meditation' not in ctrl._auto_started)
        konsole = MappingRule('org.kde.konsole', title_exceptions=['htop'])
        editor = MappingRule('code', title_matches=['novel'])
        ctrl.set_rules('Meditation', [konsole, editor])
        check('set_rules installs every trigger in order',
              [r.to_json() for r in ctrl.mapping_for('Meditation')]
              == [konsole.to_json(), editor.to_json()])
        check('unmapped habits still read as None',
              ctrl.mapping_for('no such habit') is None)
        check('mapped_classes ticks every trigger class in the picker',
              ctrl.mapped_classes('Meditation')
              == {'org.kde.konsole', 'code'})

        # trigger 1: the terminal (nothing excluded in its title) + a press
        ctrl._backend.active_class = 'org.kde.konsole'
        ctrl._backend.active_caption = 'zsh — konsole'
        ctrl._backend.focus.update('org.kde.konsole', False, 'zsh — konsole')
        ctrl._backend.focus.changed_at = time.monotonic() - 5
        ctrl._input.last_key = time.monotonic()
        ctrl._input.last_activity = time.monotonic()
        ctrl._tick()
        check('the first trigger (konsole) alone starts the timer',
              'Meditation' in running)
        check('matched_rule names the trigger that fired',
              (ctrl.matched_rule('Meditation')
               or MappingRule('')).window_class == 'org.kde.konsole')
        # straight on to the editor project: still focused via trigger
        # 2 — the SAME session simply continues, no stop in between
        ctrl._backend.active_class = 'code'
        ctrl._backend.active_caption = 'chapter3.md — novel — VSCode'
        ctrl._backend.focus.update('code', False,
                                   'chapter3.md — novel — VSCode')
        ctrl._tick()
        check('switching to the second trigger keeps the session running',
              'Meditation' in running)
        check('matched_rule follows the active window to trigger 2',
              (ctrl.matched_rule('Meditation')
               or MappingRule('')).window_class == 'code')
        # a code window that is NOT the project: no trigger covers it
        ctrl._backend.active_caption = 'main.py — VSCode'
        ctrl._backend.focus.update('code', False, 'main.py — VSCode')
        ctrl._tick()
        check('a window no trigger covers auto-stops',
              'Meditation' not in running)
        check('matched_rule is None when nothing matches',
              ctrl.matched_rule('Meditation') is None)
        # back to the terminal: trigger 1 restarts it (press inside)
        ctrl._backend.active_class = 'org.kde.konsole'
        ctrl._backend.active_caption = 'zsh — konsole'
        ctrl._backend.focus.update('org.kde.konsole', False, 'zsh — konsole')
        ctrl._backend.focus.changed_at = time.monotonic() - 5
        ctrl._input.last_key = time.monotonic()
        ctrl._tick()
        check('returning to the first trigger restarts the timer',
              'Meditation' in running)
        # trigger 1's own exception: htop in the caption stops it
        ctrl._backend.active_caption = 'htop — konsole'
        ctrl._backend.focus.update('org.kde.konsole', False,
                                   'htop — konsole')
        ctrl._tick()
        check("a trigger's own exception stops the timer",
              'Meditation' not in running)

        # the triggers persist as a json list and reload intact
        with open(_ad_mod.CONFIG_FILE) as f:
            saved = json.load(f)
        check('triggers persist as a json list',
              saved['mappings']['Meditation']
              == [konsole.to_json(), editor.to_json()])
        ctrl._mappings = {}
        ctrl._load_config()
        check('the saved trigger list reloads intact',
              [r.to_json() for r in ctrl.mapping_for('Meditation')]
              == [konsole.to_json(), editor.to_json()])

        # config upgrade path: every older form still loads as a list
        with open(_ad_mod.CONFIG_FILE, 'w') as f:
            json.dump({'mappings': {
                'A': 'code',                           # legacy string
                'B': {'class': 'konsole',              # single rule dict
                      'title_exceptions': ['htop']},
                'C': [{'class': 'x'},                 # current list form
                      {'class': 'y', 'title_matches': ['z']}],
                'D': [{'title_matches': ['orphan']}],  # class-less → dropped
            }}, f)
        ctrl._load_config()
        check('config upgrade: legacy string, rule dict and list all load',
              [r.to_json() for r in ctrl.mapping_for('A')]
              == [{'class': 'code'}]
              and [r.to_json() for r in ctrl.mapping_for('B')]
              == [{'class': 'konsole', 'title_exceptions': ['htop']}]
              and [r.to_json() for r in ctrl.mapping_for('C')]
              == [{'class': 'x'}, {'class': 'y', 'title_matches': ['z']}]
              and ctrl.mapping_for('D') is None)
        check('rules_from_json drops class-less rules',
              [r.window_class for r in rules_from_json(
                  [{'class': 'a'}, 'b', {'class': ''}, 42])] == ['a', 'b'])
        # the quick picker's path still replaces everything with one rule
        ctrl.set_rule('Meditation', MappingRule('firefox'))
        check('set_rule (quick picker) replaces all triggers with one',
              [r.window_class for r in ctrl.mapping_for('Meditation')]
              == ['firefox'])
    finally:
        _ad_mod.CONFIG_FILE, _ad_mod.CONFIG_DIR = _real_cfg_file, _real_cfg_dir

    # dialog-construction regression guard: a NameError/AttributeError
    # inside either dialog's __init__ once crashed the whole widget
    print('[8b] trigger/history dialogs construct cleanly')
    from pc_auto_detect_dialog import PcAutoDetectDialog as _RuleDlg

    class _StubCtrl:
        def __init__(self, rules):
            self.rules = rules
            self.saved = None
            self.cleared = False

        def mapping_for(self, h):
            return list(self.rules)

        def active_window(self):
            return ('org.kde.konsole', 'nvim — opencode')

        def request_raw_windows(self, cb):
            cb([('org.kde.konsole', 'zsh'), ('code', 'x.py — code')])

        def set_rules(self, h, rules):
            self.saved = rules

        def clear_mapping(self, h):
            self.cleared = True

    stub = _StubCtrl([MappingRule('code'),
                      MappingRule('org.kde.konsole',
                                  title_matches=['opencode'])])
    rule_dlg = _RuleDlg(stub, 'Meditation')
    check('trigger editor lists every existing trigger',
          len(rule_dlg._groups) == 2
          and rule_dlg._groups[0].class_edit.text() == 'code'
          and rule_dlg._groups[1].only_list.patterns() == ['opencode'])
    check('summary spells out every trigger',
          '• code' in rule_dlg.summary.text()
          and 'org.kde.konsole' in rule_dlg.summary.text())
    rule_dlg._test_rules()
    check('test names the one trigger that matches the active window',
          '✓' in rule_dlg.note.text() and 'Trigger 2' in rule_dlg.note.text())
    # the summary is live: pattern add / removal, class edits and
    # trigger add / removal all show up at once (the old editor only
    # followed the class field)
    only = rule_dlg._groups[1].only_list
    only.add_pattern('scratch')
    only.takeItem(0)                    # drops "opencode"
    check('summary follows pattern adds and removals',
          'scratch' in rule_dlg.summary.text()
          and 'opencode' not in rule_dlg.summary.text())
    only.clear()
    only.add_pattern('opencode')        # restore the original trigger
    rule_dlg._groups[0].class_edit.setText('vscodium')
    check('summary follows class edits',
          '• vscodium' in rule_dlg.summary.text())
    rule_dlg._groups[0].class_edit.setText('code')
    extra = rule_dlg._append_group(MappingRule('firefox'))
    check('a new trigger shows up in the summary at once',
          '• firefox' in rule_dlg.summary.text())
    rule_dlg._remove_group(extra)
    check('a removed trigger leaves the summary',
          'firefox' not in rule_dlg.summary.text())
    # a trigger with patterns but no class blocks the save…
    rule_dlg._append_group(MappingRule('', title_matches=['orphan']))
    rule_dlg._save()
    check('a trigger with patterns but no class blocks the save',
          stub.saved is None and 'no window class' in rule_dlg.note.text())
    # …while an untouched "Add trigger" slot is simply skipped
    rule_dlg._remove_group(rule_dlg._groups[-1])
    check('removing a trigger renumbers the rest',
          len(rule_dlg._groups) == 2
          and rule_dlg._groups[-1].title() == 'Trigger 2')
    rule_dlg._append_group(MappingRule(''))
    rule_dlg._save()
    check('a blank trigger slot is skipped; every real trigger is saved',
          stub.saved is not None
          and [r.to_json() for r in stub.saved]
          == [{'class': 'code'},
              {'class': 'org.kde.konsole', 'title_matches': ['opencode']}])
    rule_dlg.deleteLater()

    # "Add trigger…" without a desktop backend yields a blank slot
    blind = _StubCtrl([])
    blind.request_raw_windows = lambda cb: cb([])
    blind_dlg = _RuleDlg(blind, 'Meditation')
    blind_dlg._add_trigger()
    check('add trigger with no window list falls back to a blank trigger',
          len(blind_dlg._groups) == 2
          and blind_dlg._groups[-1].is_blank()
          and 'by hand' in blind_dlg.note.text())
    blind_dlg.deleteLater()

    # no triggers left on OK == removing the mapping
    empty_stub = _StubCtrl([MappingRule('code')])
    empty_dlg = _RuleDlg(empty_stub, 'Meditation')
    empty_dlg._remove_group(empty_dlg._groups[0])
    check('summary says so once every trigger is removed',
          not empty_dlg._groups and 'No triggers' in empty_dlg.summary.text())
    empty_dlg._save()
    check('saving with no triggers left clears the mapping',
          empty_stub.cleared)
    empty_dlg.deleteLater()

    import pc_history_dialog as pcd
    hist_dlg = pcd.PcHistoryDialog()
    check('history dialog constructs', hist_dlg.list.count() >= 0)
    hist_dlg.deleteLater()

    # evdev parsing: only KEYBOARD key DOWN counts — movement and
    # mouse/touch BUTTON clicks never do (typing is the sole
    # auto-start trigger) — and the timestamps must be the KERNEL's
    # (CLOCK_MONOTONIC), never the moment our thread parsed the chunk:
    # read-time stamping was the false-auto-start bug (the raising
    # press raced the activation DBus signal and could compare as
    # newer, so merely toggling to a mapped window started its timer)
    def _rec(ts, ev_type, code, value):
        sec = int(ts)
        return _struct.pack('<QQHHi', sec, int((ts - sec) * 1e6),
                            ev_type, code, value)

    now = time.monotonic()
    press_rec = _rec(now - 0.5, 0x01, 30, 1)   # KEY_A down (kernel ts)
    rel_rec = _rec(now - 0.4, 0x02, 0, 5)      # mouse movement
    last_ts, press_ts = _buffer_times(press_rec + rel_rec)
    check('evdev: press detected in chunk', press_ts is not None)
    check('evdev: press keeps its KERNEL timestamp, not parse time',
          press_ts is not None and abs(press_ts - (now - 0.5)) < 0.01
          and last_ts is not None and abs(last_ts - (now - 0.4)) < 0.01)
    check('evdev: pure mouse movement is not a press',
          _buffer_times(rel_rec * 3)[1] is None)
    check('evdev: mouse BUTTON click is not a trigger (typing only)',
          _buffer_times(_rec(now, 0x01, 0x110, 1)   # BTN_LEFT down
                        + _rec(now, 0x01, 0x14a, 1)  # BTN_TOUCH down
                        )[1] is None)
    check('evdev: release / autorepeat are not presses',
          _buffer_times(_rec(now, 0x01, 30, 0)
                        + _rec(now, 0x01, 30, 2))[1] is None)
    check('evdev: unparseable chunk yields no timestamps',
          _buffer_times(b'hello') == (None, None))

    # ── input monitor survives device churn (the long-uptime bug) ──────
    # A monitor that opens /dev/input once at startup goes blind when a
    # keyboard is re-enumerated (BT reconnect, dock replug, resume) —
    # idle_seconds() then grows forever and auto-start never fires.
    print('[9] auto-detect input monitor survives device changes')
    import os as _os
    from auto_detect import InputActivityMonitor

    mon = InputActivityMonitor()
    mon.rescan_interval = 0.3          # rescan fast for the test
    fake_devs = {}                     # path -> read end (a pipe)

    def fake_scan():
        live = {}
        for path, fd in list(fake_devs.items()):
            try:
                _os.fstat(fd)          # still open?
                live[path] = _os.dup(fd)   # fresh fd, like a real open
            except OSError:
                pass
        return live
    mon._scan_devices = fake_scan

    r1, w1 = _os.pipe()
    _os.set_blocking(r1, False)
    fake_devs['/dev/input/fake0'] = r1
    mon.start()
    check('input monitor started with a device',
          mon.available and mon._thread is not None
          and mon._thread.is_alive())
    time.sleep(1.3)                    # no input → must go idle
    check('no input → idle time grows', mon.idle_seconds() > 1.0)
    _os.write(w1, b'hello')
    time.sleep(0.4)
    check('activity registered from the first device',
          mon.idle_seconds() < 1.0)

    # the device is replaced by a NEW node (BT reconnect / replug):
    r2, w2 = _os.pipe()                # open the replacement first so
    _os.set_blocking(r2, False)        # fd numbers can't be reused
    fake_devs.clear()
    fake_devs['/dev/input/fake1'] = r2
    _os.close(r1)
    _os.close(w1)
    time.sleep(1.3)                    # loop drops old, rescans, adopts new
    _os.write(w2, b'world')
    time.sleep(0.4)
    check('replacement device is adopted and watched',
          mon.idle_seconds() < 1.0)

    # clock-domain guard: a device stamping events in WALL-CLOCK time
    # (evdev's default when EVIOCSCLOCKID is unavailable) must not
    # poison last_key with another clock's numbers — the read-time
    # fallback keeps the timestamp in the monotonic domain
    now = time.monotonic()
    wall = time.time()
    _os.write(w2, _struct.pack('<QQHHi', int(wall),
                               int((wall - int(wall)) * 1e6),
                               0x01, 30, 1))     # KEY_A down, wall clock
    time.sleep(0.4)
    check('wall-clock device falls back to read-time stamping',
          now - 5 < mon.last_key < now + 5)
    mon.stop()
    mon._thread.join(2.0)
    check('monitor thread exits on stop', not mon._thread.is_alive())
    _os.close(r2)
    _os.close(w2)

    # ── circle menu opens the tail bridge dashboard ─────────────────────
    print('[10] tail bridge dashboard menu entry')
    import types as _types
    from pc_bubble_widget import TAIL_DASHBOARD_URL, open_tail_dashboard
    check('dashboard URL points at the tail bridge',
          TAIL_DASHBOARD_URL == 'http://localhost:8001/')

    spawned = []

    def _fake_popen(argv, **kw):
        spawned.append((argv, kw))

    _real_sub = widget_mod.subprocess
    widget_mod.subprocess = _types.SimpleNamespace(Popen=_fake_popen,
                                                   DEVNULL=-3)
    try:
        open_tail_dashboard()
    finally:
        widget_mod.subprocess = _real_sub
    check('menu action opens the dashboard via xdg-open',
          spawned and spawned[0][0] == ['xdg-open',
                                        'http://localhost:8001/'])
    check('wayland flag injected for the custom firefox build',
          spawned and spawned[0][1].get('env', {}).get(
              'MOZ_ENABLE_WAYLAND') == '1')

    # xdg-open unavailable → QDesktopServices fallback
    opened = []

    class _FakeDesktopServices:
        @staticmethod
        def openUrl(url):
            opened.append(url.toString())

    def _raise_popen(argv, **kw):
        raise OSError('no xdg-open')

    _real_sub = widget_mod.subprocess
    _real_ds = widget_mod.QDesktopServices
    widget_mod.subprocess = _types.SimpleNamespace(Popen=_raise_popen,
                                                   DEVNULL=-3)
    widget_mod.QDesktopServices = _FakeDesktopServices
    try:
        open_tail_dashboard()
    finally:
        widget_mod.subprocess = _real_sub
        widget_mod.QDesktopServices = _real_ds
    check('falls back to QDesktopServices when xdg-open is missing',
          opened == ['http://localhost:8001/'])

    bubble.close()
    app.quit()
    print()
    if failures:
        print('FAILED: {}'.format(', '.join(failures)))
        return 1
    print('ALL CHECKS PASSED')
    return 0


if __name__ == '__main__':
    sys.exit(main())
