"""The selected top connector adapter, its shared pins and deliberate power control."""

from quartermaster.system.topboard import BOARDS
from quartermaster.ui.gfx import AMBER, GOLD, MUTED, RED, TEXT, W, font
from quartermaster.ui.screens.base import TOP, Screen
from quartermaster.ui.screens.dialogs import Confirm


class TopBoardStatus(Screen):
    title = "TOP BOARD"
    refresh = 1.0

    def hints(self, app):
        if not app.top_board.active:
            return [("Esc", "Back")]
        return [("P", "Power"), ("R", "Retry setup"), ("Esc", "Back")]

    def render(self, c, app):
        board = app.top_board
        status = board.status()
        pending = app.cfg.get("top_board", "standard")
        c.text((10, TOP), "Active: " + board.label, font("bold", 12), GOLD)
        next_board = dict(BOARDS).get(pending, "Standard")
        next_text = "Next launch: " + next_board if pending != board.selected else "Selected manually; not detected"
        c.text((10, TOP + 19), next_text, font("ui", 10), AMBER if pending != board.selected else MUTED)
        if board.active:
            c.text((10, TOP + 36), "Route: %s    5 V: %s" % (status["route"], status["power"]), font("ui", 11), TEXT)
            c.text((10, TOP + 55), "Module data: not enabled", font("bold", 11), AMBER)
            c.text((10, TOP + 73), "Top USB, LoRa cap and Cap/Grove UART paused", font("ui", 9), MUTED)
            note = status["error"] or "Verify module wiring before power. Shut down before fitting or removing boards."
        else:
            c.text((10, TOP + 39), "Existing USB, LoRa cap and GPS settings apply.", font("ui", 10), TEXT)
            note = "Choose Top board in Settings, then relaunch. Shut down before fitting or removing boards."
        for index, line in enumerate(c.wrap(note, W - 20, font("ui", 10))[:3]):
            c.text((10, TOP + 91 + 12 * index), line, font("ui", 10), RED if status["error"] else MUTED)

    def handle(self, key, app):
        if key in ("P", "R") and not key.repeat and app.top_board.active:
            if key == "R":
                app.top_board_power(None)
            elif app.top_board.status()["power"] == "Off":
                app.push(Confirm("POWER TOP BOARD?", "Only power a module whose wiring and supply you verified. "
                                 "This does not enable module data.", "Power on", lambda: app.top_board_power(True)))
            else:
                app.top_board_power(False)
            return True
        return super().handle(key, app)
