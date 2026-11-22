"""Kontext-Regeln (Baustein, 22.11.2026 — REA-Idee 4 aus dem AgentZero-Sparring).

Regeln steuern Aufnahme/Alarmierung **kontextabhängig** nach Tageszeit,
Wochentag und Kamera:

  * **Sensitivity-Boost**   — Motion-Empfindlichkeit im Zeitfenster erhöhen/
                              senken (z. B. Nacht +15 → auch kleine Bewegungen)
  * **Klassen-Filter**      — nur bestimmte KI-Klassen zünden (z. B. "person"),
                              andere werden still verworfen
  * **Unterdrücken**        — in diesem Fenster gar keine Alarme (z. B.
                              Nachbarn schneiden regelmäßig den Baum um 18)
  * **Tag/Label**           — Events im Fenster bekommen ein Label
                              (z. B. "Nachtmodus") → sichtbar in der Historie

Regeln sind pro Kamera-Wunsch kombinierbar (cam_ids leer = alle Kameras).
Wiederhergestellt aus Bind-Mount-Persistenz (JSON, eine Datei für alle
Regeln), analog zu zones.json.
"""

import json
import logging
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger("rules")

# Wochentag-Codes (lokal): 0=Mo … 6=So
DAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


def _parse_hhmm(s: str) -> Optional[float]:
    """'HH:MM' -> Stunde als Float; None bei ungültigem Format."""
    try:
        h, m = s.strip().split(":")
        h, m = int(h), int(m)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            return None
        return h + m / 60.0
    except (ValueError, AttributeError):
        return None


@dataclass
class ContextRule:
    id: str
    name: str
    enabled: bool = True
    cam_ids: List[str] = field(default_factory=list)   # leer = alle
    window_start: Optional[str] = None                 # "HH:MM"
    window_end: Optional[str] = None                   # "HH:MM"
    days: List[int] = field(default_factory=list)      # leer = alle, 0=Mo
    # Effekte (kombo-frei):
    sensitivity_boost: int = 0        # -100..+100 auf Motion-Sensitivität
    require_class: Optional[str] = None  # nur KI-Klasse (z. B. "person")
    suppress: bool = False            # alle Alarme in diesem Fenster stoppen
    label: Optional[str] = None       # Tag für Events im Fenster

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ContextRule":
        return cls(
            id=str(d.get("id") or f"r{int(time.time()*1000)}"),
            name=str(d.get("name") or "Regel"),
            enabled=bool(d.get("enabled", True)),
            cam_ids=[str(c) for c in d.get("cam_ids", [])],
            window_start=d.get("window_start") or None,
            window_end=d.get("window_end") or None,
            days=[int(x) for x in d.get("days", []) if 0 <= int(x) <= 6],
            sensitivity_boost=max(-100, min(100, int(d.get("sensitivity_boost", 0)))),
            require_class=d.get("require_class") or None,
            suppress=bool(d.get("suppress", False)),
            label=d.get("label") or None,
        )

    def validate(self) -> Optional[str]:
        """Fehlermeldung oder None. Wird beim Speichern geprüft."""
        if not self.name.strip():
            return "Name fehlt"
        if self.window_start and _parse_hhmm(self.window_start) is None:
            return f"Ungültiges Start-Zeitfenster: {self.window_start}"
        if self.window_end and _parse_hhmm(self.window_end) is None:
            return f"Ungültiges End-Zeitfenster: {self.window_end}"
        if not (self.sensitivity_boost or self.require_class
                or self.suppress or self.label):
            return "Regel ohne Effekt (Boost/Filter/Unterdrücken/Label)"
        return None


@dataclass
class RuleDecision:
    allowed: bool = True
    sensitivity_adjust: int = 0
    active_rule_ids: List[str] = field(default_factory=list)
    labels: List[str] = field(default_factory=list)
    required_class: Optional[str] = None   # gesetzt, wenn eine aktive Regel filtert


class ContextRuleEngine:
    """Persistenz + Auswertung der Kontext-Regeln."""

    def __init__(self, base_dir: Path):
        self.dir = Path(base_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / "rules.json"
        self.rules: List[ContextRule] = []
        self.load()

    # ------------------------------------------------------------- Persistenz
    def load(self) -> None:
        if not self.file.exists():
            self.rules = []
            return
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
            self.rules = [ContextRule.from_dict(r) for r in data.get("rules", [])]
        except Exception as exc:
            logger.error("Regel-Datei unlesbar (%s) — starte leer", exc)
            self.rules = []

    def save(self) -> None:
        self.file.write_text(json.dumps(
            {"rules": [r.to_dict() for r in self.rules],
             "updated_at": time.time()},
            indent=2, ensure_ascii=False), encoding="utf-8")

    # ------------------------------------------------------------- CRUD
    def list(self) -> List[dict]:
        return [r.to_dict() for r in self.rules]

    def replace_all(self, raw: List[dict]) -> List[str]:
        """Gesamte Regel-Liste atomar ersetzen. Rückgabe: Fehlerliste."""
        fehler: List[str] = []
        neu: List[ContextRule] = []
        seen = set()
        for i, d in enumerate(raw):
            r = ContextRule.from_dict(d)
            if r.id in seen:
                fehler.append(f"Regel {i + 1}: doppelte ID {r.id}")
                continue
            seen.add(r.id)
            err = r.validate()
            if err:
                fehler.append(f"Regel {i + 1} ({r.name}): {err}")
                continue
            neu.append(r)
        if fehler:
            return fehler
        self.rules = neu
        self.save()
        return []

    def delete(self, rule_id: str) -> bool:
        before = len(self.rules)
        self.rules = [r for r in self.rules if r.id != rule_id]
        if len(self.rules) != before:
            self.save()
            return True
        return False

    # ------------------------------------------------------------- Auswertung
    def _active(self, rule: ContextRule, cam_id: str,
                now: float) -> bool:
        """Ist die Regel für diese Kamera + diesen Zeitpunkt aktiv?"""
        if not rule.enabled:
            return False
        if rule.cam_ids and cam_id not in rule.cam_ids:
            return False
        if rule.days and time.localtime(now).tm_wday not in rule.days:
            return False
        start, end = _parse_hhmm(rule.window_start or ""), \
                     _parse_hhmm(rule.window_end or "")
        if start is None or end is None:
            # Mindestens ein Ende fehlt → Zeitfenster unvollständig = immer aktiv
            # (Wochentag/Kamera-Filter genügen dann als Kontext).
            return True
        day_hour = time.localtime(now).tm_hour + time.localtime(now).tm_min / 60.0
        if start <= end:
            return start <= day_hour < end
        # über Mitternacht (z. B. 22:00–06:00)
        return day_hour >= start or day_hour < end

    def evaluate(self, cam_id: str, now: Optional[float] = None) -> RuleDecision:
        """Welche Regeln greifen JETZT für diese Kamera? (zeitbasiert)"""
        now = now or time.time()
        d = RuleDecision()
        for r in self.rules:
            if not self._active(r, cam_id, now):
                continue
            d.active_rule_ids.append(r.id)
            d.sensitivity_adjust += r.sensitivity_boost
            if r.suppress:
                d.allowed = False
            if r.require_class and d.required_class is None:
                d.required_class = r.require_class
            if r.label:
                d.labels.append(r.label)
        return d

    def check_trigger(self, cam_id: str, kind: str,
                      classes: Optional[List[str]] = None,
                      now: Optional[float] = None) -> RuleDecision:
        """Trigger-Entscheidung: Zeitregeln + KI-Klassen-Filter.

        kind: "motion" | "ki". Bei "ki" gilt der Klassen-Filter: wenn eine
        aktive Regel require_class setzt, zählt nur diese Klasse.
        """
        d = self.evaluate(cam_id, now)
        if kind == "ki" and d.required_class:
            if not classes or d.required_class not in classes:
                d.allowed = False
        return d

    def effective_sensitivity(self, cam_id: str, base: int,
                              now: Optional[float] = None) -> int:
        """Basis-Sensitivität + Boost aller aktiven Regeln, geklemmt 1..100."""
        d = self.evaluate(cam_id, now)
        return max(1, min(100, base + d.sensitivity_adjust))
