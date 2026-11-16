#!/usr/bin/env python3
"""
Headless smoke test for MotorMemory against sim_ioc.py.

    QT_QPA_PLATFORM=offscreen python test_gui.py

Requires the sim IOC to be running (./run_dev.sh --ioc).
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication, QMessageBox  # noqa: E402

import table_widget  # noqa: E402
import main_window  # noqa: E402
from main_window import MainWindow  # noqa: E402
from presets_model import PresetStore, parse_pasted_values, parse_pv_names  # noqa: E402
from table_widget import FIRST_MOTOR_COL, LIVE_ROW, C_NONE, C_OK  # noqa: E402


def spin(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        global failures
        failures += 1


failures = 0


def main():
    global failures
    # --- pure model tests
    check(parse_pv_names("SIM:MMS:01.RBV, SIM:MMS:02 SIM:MMS:01") == ["SIM:MMS:01", "SIM:MMS:02"], "parse_pv_names")
    check(parse_pasted_values("A\t1\t2\n# c\n3, 4\n5 6") == [["A", "1", "2"], ["3", "4"], ["5", "6"]], "parse_pasted_values")

    app = QApplication([])
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "presets.json")
    store = PresetStore(path)
    store.load()
    win = MainWindow(store, hutch="TST")
    win.show()
    tw = win.docks[0].view

    # fake eLog client: records posts
    posts = []

    class FakeElog:
        logbooks = {"experiment": "tstx12345"}

        def __init__(self, hutch):
            posts.append(("__login__", hutch))

        def post(self, msg, tags=None, title=None, experiment=True, facility=False):
            posts.append((title, msg, tags))

    win.elog.available = True
    win.elog._client_factory = FakeElog
    win.EDIT_BATCH_MS = 1000
    win._edit_timer.setInterval(1000)
    win.elog_chk.setEnabled(True)
    win.elog_chk.setChecked(True)
    check(win.elog.enabled, "eLog checkbox enables posting")

    def wait_posts(n, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end and len([p for p in posts if p[0] != "__login__"]) < n:
            spin(app, 0.05)
        return [p for p in posts if p[0] != "__login__"]

    # add motors
    tw.pv_edit.setText("SIM:MMS:01 SIM:MMS:02.RBV SIM:MMS:03")
    tw._on_add_motor()
    spin(app, 2.0)
    check(len(tw.motors) == 3, "3 motor columns created")
    check(all(m.connected for m in tw.motors), "all motors connected")
    check(tw.motors[0].desc == "sim x stage" and tw.motors[0].egu == "mm", f"DESC/EGU read ({tw.motors[0].desc!r})")
    live = tw.table.item(LIVE_ROW, FIRST_MOTOR_COL).text()
    check(live != "" and live != "disconnected", f"LIVE cell shows readback ({live})")

    # start from a known state (the sim IOC keeps positions between runs)
    for m in tw.motors:
        m.move(0.0)
    end = time.time() + 15
    while time.time() < end and not all(m.readback is not None and abs(m.readback) < 1e-6 and not m.moving for m in tw.motors):
        spin(app, 0.05)

    # capture current (monkeypatch input dialog)
    table_widget.QInputDialog.getText = staticmethod(lambda *a, **k: ("Home", True))
    tw._on_capture()
    spin(app, 0.2)
    check(len(tw.model.presets) == 1 and tw.model.presets[0].name == "Home", "capture current created preset")
    got = wait_posts(2)  # 'added 3 motor columns' + 'captured'
    check(
        len(got) >= 2 and "captured 'Home'" in got[-1][0] and "SIM:MMS:01" in got[-1][1] and "motormemory" in got[-1][2],
        f"capture posted to eLog ({[g[0] for g in got]})",
    )
    nposts = len(got)

    # paste values as new rows
    app.clipboard().setText("PosA\t1.5\t-2.0\t0.25\n2.0\t2.0\t2.0")
    tw.table.setCurrentItem(None)
    tw._on_paste_values()
    spin(app, 0.2)
    check(len(tw.model.presets) == 3, "paste added 2 rows")
    check(tw.model.presets[1].values == [1.5, -2.0, 0.25], f"pasted values parsed {tw.model.presets[1].values}")
    check(tw.model.presets[2].name.startswith("Pasted"), "unnamed pasted row got default name")

    # edit a cell by hand
    item = tw.table.item(2, FIRST_MOTOR_COL + 2)
    item.setText("0.5")
    spin(app, 0.2)
    check(tw.model.presets[1].values[2] == 0.5, "cell edit updates model")
    item.setText("abc")
    spin(app, 0.2)
    check(tw.model.presets[1].values[2] == 0.5 and item.text() == "0.500", "invalid edit rejected")
    item.setText("0.75")
    spin(app, 0.1)
    got = wait_posts(nposts + 2)  # paste post + one batched edit post
    edit_posts = [g for g in got if "edit" in g[0]]
    check(
        len(edit_posts) == 1 and "0.500" in edit_posts[0][1] and "0.750" in edit_posts[0][1] and "0.250" in edit_posts[0][1],
        f"typed edits batched into one eLog post ({[g[0] for g in got]})",
    )
    item.setText("0.5")
    spin(app, 0.1)
    nposts = len(wait_posts(len(got) + 1))

    # park motors away from PosA so the restore really moves them
    for m in tw.motors:
        m.move(0.0)
    spin(app, 2.5)

    # "Home" row was captured at 0,0,0 => should be green now that motors are parked at 0
    home_cols = [tw.table.item(1, FIRST_MOTOR_COL + i).background().color().name() for i in range(3)]
    check(all(c == C_OK.name() for c in home_cols), f"row at live position is green {home_cols}")
    posa_cols = [tw.table.item(2, FIRST_MOTOR_COL + i).background() for i in range(3)]
    check(all(b.style() == C_NONE.style() for b in posa_cols), "row away from live position is uncoloured")

    def wait_idle(timeout=20.0):
        end = time.time() + timeout
        while time.time() < end and tw.move_busy:
            spin(app, 0.05)
        spin(app, 0.3)
        return not tw.move_busy

    def find_post(substr, timeout=5.0, after=0):
        end = time.time() + timeout
        while time.time() < end:
            hits = [g for g in posts[after:] if g[0] != "__login__" and substr in g[0]]
            if hits:
                return hits[-1]
            spin(app, 0.05)
        return None

    # --- sequential move (default) to PosA: one motor at a time, column order
    check(tw.model.move_mode == "sequential" and tw.mode_combo.currentData() == "sequential", "default move mode is sequential")
    warned = []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(a))
    tw.table.clearSelection()
    tw.table.selectRow(2)
    p0 = len(posts)
    tw._on_move()
    check(tw.move_busy and "Abort" in tw.btn_restore.text(), "button becomes Abort during a sequence")
    tw._on_move_menu()  # second request in the same table is refused
    check(tw._pending_move is not None and tw._pending_move["preset"] == "PosA", "second move in same table refused")
    max_simul, first_moving = 0, []
    end = time.time() + 20
    while time.time() < end and tw.move_busy:
        spin(app, 0.02)
        moving = [i for i, m in enumerate(tw.motors) if m.moving]
        max_simul = max(max_simul, len(moving))
        for i in moving:
            if i not in first_moving:
                first_moving.append(i)
    spin(app, 0.3)
    check(not warned, "no warning when all motors move")
    check(max_simul == 1, f"never more than one motor moving at once (max {max_simul})")
    check(first_moving == [0, 1, 2], f"motors started in column order {first_moving}")
    rb = [m.readback for m in tw.motors]
    check(all(abs(a - b) < 0.01 for a, b in zip(rb, [1.5, -2.0, 0.5])), f"motors reached PosA targets {rb}")
    cols = [tw.table.item(2, FIRST_MOTOR_COL + i).background().color().name() for i in range(3)]
    check(all(c == C_OK.name() for c in cols), f"PosA cells now green {cols}")
    mv = find_post("\u2192 'PosA'", after=p0)
    check(
        mv is not None and "at target" in mv[1] and "0.000" in mv[1] and "1.500" in mv[1]
        and "sequential" in mv[1] and "Started" in mv[1] and "Skipped" not in mv[1],
        "sequential move posted once with mode, times, from/target/final",
    )
    home_cols = [tw.table.item(1, FIRST_MOTOR_COL + i).background() for i in range(3)]
    check(all(b.style() == C_NONE.style() for b in home_cols), "Home row no longer green")

    # --- opt-out: All at once
    tw.mode_combo.setCurrentIndex(1)
    check(tw.model.move_mode == "parallel", "mode combo sets parallel")
    tw.table.clearSelection()
    tw.table.selectRow(1)  # Home (0, 0, 0)
    p0 = len(posts)
    tw._on_move()
    spin(app, 0.3)
    check(sum(m.moving for m in tw.motors) >= 2, "All at once moves motors simultaneously")
    check(wait_idle(), "parallel move finishes")
    mv = find_post("\u2192 'Home'", after=p0)
    check(mv is not None and "all at once" in mv[1], "parallel move post says all at once")
    tw.mode_combo.setCurrentIndex(0)

    # --- motors already at target get no put
    puts = []
    for m in tw.motors:
        orig = m.move
        m.move = (lambda t, m=m, orig=orig: (puts.append(m.base), orig(t))[1])
    tw.model.add_preset("Mix", [0.0, 1.0, 0.0])
    tw._rebuild()
    tw.table.clearSelection()
    tw.table.selectRow(len(tw.model.presets))
    p0 = len(posts)
    tw._on_move()
    check(wait_idle(), "Mix move finishes")
    check(puts == ["SIM:MMS:02"], f"only the motor off target was commanded {puts}")
    mv = find_post("\u2192 'Mix'", after=p0)
    check(mv is not None and mv[1].count("at target (not moved)") == 2, "post marks motors already at target")

    # --- abort mid-sequence: remaining motors are not commanded
    puts.clear()
    tw.table.clearSelection()
    tw.table.selectRow(2)  # PosA
    p0 = len(posts)
    tw._on_move()
    end = time.time() + 5
    while time.time() < end and not tw.motors[0].moving:
        spin(app, 0.02)
    tw._on_move()  # button is Abort now
    check(not tw.move_busy, "abort ends the sequence")
    spin(app, 1.5)
    check(puts == ["SIM:MMS:01"], f"after abort only the first motor was commanded {puts}")
    check(abs(tw.motors[1].readback - 1.0) < 0.01 and abs(tw.motors[2].readback) < 0.01, "aborted motors did not move")
    mv = find_post("\u2192 'PosA'", after=p0)
    check(mv is not None and "Aborted by user after 1 of 3" in mv[1], "abort recorded in eLog post")

    # --- timeout: sequence stops at the slow motor
    tw.MOVE_TIMEOUT = 1.0
    tw.model.add_preset("Far", [8.0, 5.0, 5.0])
    tw._rebuild()
    tw.table.clearSelection()
    tw.table.selectRow(len(tw.model.presets))
    puts.clear()
    warned.clear()
    p0 = len(posts)
    tw._on_move()
    check(wait_idle(8), "timed-out sequence ends")
    check(puts == ["SIM:MMS:01"], f"motors after the timed-out one not commanded {puts}")
    check(len(warned) == 1 and "still moving" in warned[0][2], "popup on sequence timeout")
    mv = find_post("\u2192 'Far'", after=p0)
    check(mv is not None and "Sequence stopped" in mv[1], "timeout recorded in eLog post")
    tw.MOVE_TIMEOUT = 60.0
    for m in tw.motors:
        m.move = type(m).move.__get__(m)
    # park again and remove helper presets
    for m in tw.motors:
        m.move(0.0)
    spin(app, 5.0)
    del tw.model.presets[-2:]
    tw._rebuild()

    # --- out-of-limits value -> warning, other motors still move
    warned.clear()
    tw.model.presets[2].values[0] = 500.0
    tw._rebuild()
    tw.table.selectRow(3)
    p0 = len(posts)
    tw._on_move()
    spin(app, 0.3)
    check(len(warned) == 1 and "soft limits" in warned[0][2], "warning popup for skipped motor")
    check(wait_idle(), "move with skipped motor finishes")
    mv = find_post("\u2192 'Pasted'", after=p0)
    check(mv is not None and "Skipped" in mv[1] and "soft limits" in mv[1], "move post lists skipped motors")

    # rename a column
    table_widget.QInputDialog.getText = staticmethod(lambda *a, **k: ("Sample X", True))
    tw._rename_motor(FIRST_MOTOR_COL)
    hdr = tw.table.horizontalHeaderItem(FIRST_MOTOR_COL).text()
    check("Sample X" in hdr and "SIM:MMS:01" in hdr, f"header shows alias and PV: {hdr!r}")

    # autosave then reload
    spin(app, 1.0)
    check(os.path.exists(path), "presets.json autosaved")
    store2 = PresetStore(path)
    store2.load()
    check(
        store2.tables[0].motors == ["SIM:MMS:01", "SIM:MMS:02", "SIM:MMS:03"]
        and [p.name for p in store2.tables[0].presets] == ["Home", "PosA", "Pasted"]
        and store2.tables[0].aliases == ["Sample X", None, None]
        and store2.tables[0].move_mode == "sequential",
        "reloaded file matches (incl. alias, move mode)",
    )
    from presets_model import Table as _T
    check(_T.from_dict({"name": "old", "motors": ["A"]}).move_mode == "sequential", "old file without move_mode loads as sequential")
    check(_T.from_dict({"name": "p", "motors": [], "move_mode": "parallel"}).move_mode == "parallel", "parallel mode round-trips")

    # remove motor column
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    tw._remove_motor(FIRST_MOTOR_COL + 1)
    spin(app, 0.2)
    check(
        len(tw.motors) == 2 and all(len(p.values) == 2 for p in tw.model.presets) and tw.model.aliases == ["Sample X", None],
        "remove motor column keeps aliases aligned",
    )

    # delete preset
    tw.table.clearSelection()
    tw.table.selectRow(1)
    tw._on_delete_preset()
    spin(app, 0.2)
    check([p.name for p in tw.model.presets] == ["PosA", "Pasted"], "delete preset row")

    # dock layout: new table, float it, tile, tab, layout persistence
    main_window.QInputDialog.getText = staticmethod(lambda *a, **k: ("Diode", True))
    win._new_table()
    spin(app, 0.2)
    check(len(win.docks) == 2 and win.docks[1].model.name == "Diode", "new table creates a dock")
    got = wait_posts(nposts + 1)
    check(any("Diode: table created" in g[0] for g in got), "table creation posted")
    win.docks[1].setFloating(True)
    spin(app, 0.2)
    check(win.docks[1].isFloating() and win.docks[1].view.motors == [], "dock can float")
    win.docks[1].close()
    spin(app, 0.2)
    check(not win.docks[1].isFloating() and win.docks[1].isVisible(), "closing a floating dock re-docks it")
    win.docks[1].setFloating(True)
    spin(app, 0.1)
    win._tile_all()
    spin(app, 0.2)
    check(all(not d.isFloating() and d.isVisible() for d in win.docks), "tile all docks everything")
    check(len(win.tabifiedDockWidgets(win.docks[0])) == 0, "tiled docks are not tabbed")
    win._tab_all()
    spin(app, 0.2)
    check(win.docks[1] in win.tabifiedDockWidgets(win.docks[0]), "stack as tabs re-tabs docks")
    win.docks[1].close()
    spin(app, 0.1)
    check(not win.docks[1].isVisible(), "closing a dock hides it")
    win._fill_view_menu()
    acts = [a for a in win.view_menu.actions() if a.isCheckable()]
    check([a.text() for a in acts] == ["Table 1", "Diode"] and [a.isChecked() for a in acts] == [True, False],
          "Tables menu lists docks with visibility")
    acts[1].setChecked(True)
    spin(app, 0.1)
    check(win.docks[1].isVisible(), "Tables menu re-shows a hidden dock")
    uid = win.docks[1].model.uid
    win._set_active(win.docks[1])
    win._delete_table()
    spin(app, 0.1)
    check(len(win.docks) == 1 and all(t.uid != uid for t in store.tables), "delete table removes dock and model")
    got = wait_posts(len(got) + 1)
    check(any("Diode: table deleted" in g[0] for g in got), "table deletion posted")
    win.elog_chk.setChecked(False)
    n0 = len(got)
    win._post_event(store.tables[0], "should not post", [], [])
    spin(app, 0.5)
    check(len(wait_posts(n0 + 1, 0.5)) == n0, "nothing posted when checkbox off")

    win.close()
    spin(app, 0.3)
    store3 = PresetStore(path)
    store3.load()
    check(store3.tables[0].uid == store.tables[0].uid, "table id persisted")
    print(f"\n{failures} failure(s)")
    QTimer.singleShot(0, app.quit)
    app.exec_()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
