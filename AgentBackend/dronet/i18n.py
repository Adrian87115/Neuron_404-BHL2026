"""Operator-facing strings. Add a language by adding a dict to STRINGS."""

from __future__ import annotations

LANG_NAMES = {"pl": "Polish", "en": "English"}

INCIDENT_TYPES = ["flood", "fire", "collapsed_building", "traffic_incident", "people_in_danger", "none", "unknown"]

STRINGS: dict[str, dict[str, str]] = {
    "pl": {
        "type.flood": "powódź",
        "type.fire": "pożar",
        "type.collapsed_building": "zawalony budynek",
        "type.traffic_incident": "wypadek drogowy",
        "type.people_in_danger": "osoby w zagrożeniu",
        "type.none": "brak zdarzenia",
        "type.unknown": "nieznany (do weryfikacji)",
        "map.title": "DroNet – mapa sytuacyjna",
        "map.updated": "Ostatnia aktualizacja",
        "map.legend": "Legenda",
        "map.sev_low": "ważność 0–1",
        "map.sev_mid": "ważność 2–3",
        "map.sev_high": "ważność 4–5",
        "map.review": "przerywany obrys = do weryfikacji",
        "map.focus_area": "obszar patrolu wskazany dronowi",
        "map.drone": "dron",
        "map.base": "Baza",
        "map.type": "Typ",
        "map.severity": "Ważność",
        "map.people": "Widoczne osoby",
        "map.description": "Opis",
        "map.confidence": "Pewność",
        "map.position": "Pozycja",
        "map.time": "Czas",
        "map.drone_id": "Dron",
        "map.photos": "Liczba zdjęć",
        "map.needs_review": "WYMAGA WERYFIKACJI",
        "map.incidents": "Incydenty",
        "report.title": "DroNet – raport incydentów",
        "report.generated": "Wygenerowano",
        "report.none": "Brak wykrytych incydentów.",
        "report.count": "Liczba incydentów",
        "cmd.status": "Status dronów, kolejki analizy i incydentów",
        "cmd.incidents": "Lista incydentów (z bazy danych)",
        "cmd.plan": "Utwórz plan działań dla służb ratunkowych",
        "cmd.pause": "Wstrzymaj symulator dronów",
        "cmd.resume": "Wznów symulator dronów",
        "cmd.map": "Ścieżka do mapy i raportu",
        "cmd.help": "Pomoc",
        "alert.new": "NOWY INCYDENT",
        "alert.escalated": "ESKALACJA",
        "alert.unconfirmed": "niepotwierdzony – wymaga weryfikacji",
        "alert.next": "Co dalej: `/incident {id}` · `/focus all #{id}` · `/plan`",
        "alert.pending": "🚨 Alerty od Twojej ostatniej wiadomości:",
        "alert.desktop_title": "DroNet: {kind} #{id} – {type}",
        "alert.desktop_body": "Ważność {sev}/5, osoby: {people}. {desc}",
        "cmd.reset": "Restart wszystkiego: kasuje bazę, zdjęcia, mapę i raporty, drony startują od nowa",
        "msg.reset_confirm": ("⚠ To usunie WSZYSTKIE dane: incydenty, zdjęcia, telemetrię, mapę, raport i plan, "
                              "a drony wystartują od nowa z bazy. Wpisz **/reset tak**, aby potwierdzić."),
        "msg.reset_done": "✅ Zresetowano. Baza danych jest pusta, drony startują z bazy z pełną baterią.",
        "msg.map_opened": "Otworzyłem mapę w przeglądarce (odświeża się co 5 s).",
        "msg.map_open_failed": "Nie udało się otworzyć przeglądarki – otwórz mapę ręcznie:",
        "cmd.report": "Raport ze zdjęciami najpoważniejszych incydentów (w czacie)",
        "cmd.photos": "Ostatnie zdjęcia z dronów (opcjonalnie: /photos drone-1)",
        "cmd.incident": "Incydent ze zdjęciami, np. /incident 3",
        "cmd.focus": "Skieruj drony: /focus drone-1 północ | /focus all #3 | /focus drone-2 52.23 21.01",
        "cmd.patrol": "Powrót do patrolowania całego obszaru: /patrol drone-1 | /patrol all",
        "cmd.recall": "Odeślij drona do bazy: /recall drone-1 | /recall all",
        "dir.north": "północ", "dir.north_east": "północny wschód", "dir.east": "wschód",
        "dir.south_east": "południowy wschód", "dir.south": "południe", "dir.south_west": "południowy zachód",
        "dir.west": "zachód", "dir.north_west": "północny zachód", "dir.center": "centrum",
        "dir.incident": "okolica incydentu",
        "msg.focus": "{drones} → {target} (obszar: {box}). Drony patrolują teraz tylko ten obszar.",
        "msg.patrol": "{drones} → patrol całego obszaru.",
        "msg.recalled": "Do bazy wracają: {drones}.",
        "msg.none_flying": "Żaden z wybranych dronów nie jest w locie (ładuje się lub już wraca).",
        "msg.no_incident": "Nie ma incydentu #{id}.",
        "msg.usage_focus": "Użycie: /focus <drone-1|all> <kierunek|#id_incydentu|lat lon> – kierunki: {dirs}",
        "msg.error": "Błąd: {err}",
        "status.focus": "obszar",
        "status.whole_area": "cały obszar",
        "chat.report_title": "Raport zdjęciowy incydentów",
        "chat.latest_photos": "Ostatnie zdjęcia z dronów",
        "chat.photo": "Zdjęcie",
        "chat.full_photo": "pełne zdjęcie",
        "chat.photo_missing": "brak pliku zdjęcia",
        "chat.not_analysed": "jeszcze nieprzeanalizowane",
        "chat.no_photos": "Drony nie przysłały jeszcze żadnych zdjęć.",
        "msg.paused": "Symulator dronów wstrzymany.",
        "msg.resumed": "Symulator dronów wznowiony.",
        "msg.no_incidents": "Brak incydentów w bazie danych.",
        "msg.map": "Mapa: {map_url}\nRaport: {report_url}\nOstatni plan: {plan_url}",
        "msg.help": (
            "DroNet – lokalny agent analizy zdjęć z dronów.\n\n"
            "Komendy:\n"
            "- /status – stan dronów, kolejki i incydentów\n"
            "- /incidents – lista incydentów\n"
            "- /plan – plan działań dla służb\n"
            "- /pause, /resume – wstrzymanie / wznowienie symulatora\n"
            "- /map – otwórz mapę w przeglądarce, /reset – restart wszystkiego (baza, zdjęcia, symulacja)\n"
            "- /report – raport ze zdjęciami w czacie, /photos – ostatnie zdjęcia, /incident 3 – incydent ze zdjęciami\n"
            "- /focus drone-1 północ | /focus all #3 – skierowanie dronów, /patrol all – cały obszar, "
            "/recall drone-2 – powrót do bazy\n\n"
            "Możesz też pisać zwykłym językiem, np. „Jaki jest najpoważniejszy incydent?”, "
            "„Wyślij drona 2 nad incydent 3”, „Pokaż zdjęcia pożarów”."
        ),
        "msg.llm_error": "Błąd modelu językowego: {err}. Czy Ollama działa ({url})?",
        "msg.cancelled": "Przerwano.",
        "vision.failed": "Nie udało się przeanalizować zdjęcia – wymaga weryfikacji.",
        "status.header": "Status systemu DroNet",
        "status.sim": "Symulator",
        "status.running": "działa",
        "status.paused": "wstrzymany",
        "status.queue": "Zdjęcia w kolejce analizy",
        "status.photos": "Zdjęcia odebrane / przeanalizowane",
        "status.incidents": "Incydenty",
        "status.review": "do weryfikacji",
        "state.flying": "w locie",
        "state.returning": "powrót do bazy",
        "state.charging": "ładowanie",
        "plan.title": "Plan działań",
        "plan.incidents_table": "Incydenty (dane z bazy, pozycje z telemetrii dronów)",
        "plan.check": "Weryfikacja planu",
        "plan.no_kb": "Brak pasujących sekcji w bazie wiedzy ({kb}) – plan bez podstawy w procedurach",
        "plan.check_ok": "Wszystkie cytowane źródła istnieją w bazie wiedzy.",
        "plan.unknown_sources": "Nieznane źródła (sprawdź ręcznie)",
        "plan.uncited": "Rekomendacje bez źródła",
        "plan.coords_warning": "Plan zawiera współrzędne spoza bazy danych – używaj tylko tabeli powyżej",
        "plan.saved": "Plan zapisano w",
        "plan.sources": "Wykorzystane źródła",
        "plan.thinking": "Tworzę plan działań na podstawie {n} incydentów i {k} sekcji bazy wiedzy…",
    },
    "en": {
        "type.flood": "flood",
        "type.fire": "fire",
        "type.collapsed_building": "collapsed building",
        "type.traffic_incident": "traffic incident",
        "type.people_in_danger": "people in danger",
        "type.none": "no incident",
        "type.unknown": "unknown (needs review)",
        "map.title": "DroNet – situation map",
        "map.updated": "Last updated",
        "map.legend": "Legend",
        "map.sev_low": "severity 0–1",
        "map.sev_mid": "severity 2–3",
        "map.sev_high": "severity 4–5",
        "map.review": "dashed outline = needs review",
        "map.focus_area": "patrol area assigned to a drone",
        "map.drone": "drone",
        "map.base": "Base",
        "map.type": "Type",
        "map.severity": "Severity",
        "map.people": "Visible people",
        "map.description": "Description",
        "map.confidence": "Confidence",
        "map.position": "Position",
        "map.time": "Time",
        "map.drone_id": "Drone",
        "map.photos": "Photos",
        "map.needs_review": "NEEDS REVIEW",
        "map.incidents": "Incidents",
        "report.title": "DroNet – incident report",
        "report.generated": "Generated",
        "report.none": "No incidents detected.",
        "report.count": "Incidents",
        "cmd.status": "Drone, queue and incident status",
        "cmd.incidents": "List incidents (from the database)",
        "cmd.plan": "Create an action plan for emergency services",
        "cmd.pause": "Pause the drone simulator",
        "cmd.resume": "Resume the drone simulator",
        "cmd.map": "Paths to the map and report",
        "cmd.help": "Help",
        "alert.new": "NEW INCIDENT",
        "alert.escalated": "ESCALATION",
        "alert.unconfirmed": "unconfirmed – needs review",
        "alert.next": "Next: `/incident {id}` · `/focus all #{id}` · `/plan`",
        "alert.pending": "🚨 Alerts since your last message:",
        "alert.desktop_title": "DroNet: {kind} #{id} – {type}",
        "alert.desktop_body": "Severity {sev}/5, people: {people}. {desc}",
        "cmd.reset": "Restart everything: wipes the database, photos, map and reports, drones start over",
        "msg.reset_confirm": ("⚠ This deletes ALL data: incidents, photos, telemetry, map, report and plan, and the "
                              "drones start over from the base. Type **/reset yes** to confirm."),
        "msg.reset_done": "✅ Reset done. The database is empty, the drones start from the base with full batteries.",
        "msg.map_opened": "Opened the map in the browser (it refreshes every 5 s).",
        "msg.map_open_failed": "Could not open the browser - open the map manually:",
        "cmd.report": "Photo report of the most severe incidents (in the chat)",
        "cmd.photos": "Latest drone photos (optionally: /photos drone-1)",
        "cmd.incident": "An incident with its photos, e.g. /incident 3",
        "cmd.focus": "Direct drones: /focus drone-1 north | /focus all #3 | /focus drone-2 52.23 21.01",
        "cmd.patrol": "Back to patrolling the whole area: /patrol drone-1 | /patrol all",
        "cmd.recall": "Send a drone back to base: /recall drone-1 | /recall all",
        "dir.north": "north", "dir.north_east": "north-east", "dir.east": "east", "dir.south_east": "south-east",
        "dir.south": "south", "dir.south_west": "south-west", "dir.west": "west", "dir.north_west": "north-west",
        "dir.center": "centre", "dir.incident": "around incident",
        "msg.focus": "{drones} → {target} (area: {box}). The drones now patrol only this area.",
        "msg.patrol": "{drones} → patrolling the whole area.",
        "msg.recalled": "Returning to base: {drones}.",
        "msg.none_flying": "None of the selected drones is flying (charging or already returning).",
        "msg.no_incident": "There is no incident #{id}.",
        "msg.usage_focus": "Usage: /focus <drone-1|all> <direction|#incident_id|lat lon> - directions: {dirs}",
        "msg.error": "Error: {err}",
        "status.focus": "area",
        "status.whole_area": "whole area",
        "chat.report_title": "Incident photo report",
        "chat.latest_photos": "Latest drone photos",
        "chat.photo": "Photo",
        "chat.full_photo": "full photo",
        "chat.photo_missing": "photo file missing",
        "chat.not_analysed": "not analysed yet",
        "chat.no_photos": "The drones have not sent any photos yet.",
        "msg.paused": "Drone simulator paused.",
        "msg.resumed": "Drone simulator resumed.",
        "msg.no_incidents": "No incidents in the database.",
        "msg.map": "Map: {map_url}\nReport: {report_url}\nLatest plan: {plan_url}",
        "msg.help": (
            "DroNet – local drone photo analysis agent.\n\n"
            "Commands: /status, /incidents, /plan, /pause, /resume, /map, /report, /photos, /incident <id>,\n"
            "/focus <drone|all> <direction|#id|lat lon>, /patrol <drone|all>, /recall <drone|all>, /reset.\n"
            "You can also ask in plain language."
        ),
        "msg.llm_error": "Language model error: {err}. Is Ollama running ({url})?",
        "msg.cancelled": "Cancelled.",
        "vision.failed": "Photo analysis failed – needs review.",
        "status.header": "DroNet status",
        "status.sim": "Simulator",
        "status.running": "running",
        "status.paused": "paused",
        "status.queue": "Photos waiting for analysis",
        "status.photos": "Photos received / analysed",
        "status.incidents": "Incidents",
        "status.review": "need review",
        "state.flying": "flying",
        "state.returning": "returning to base",
        "state.charging": "charging",
        "plan.title": "Action plan",
        "plan.incidents_table": "Incidents (database records, positions from drone telemetry)",
        "plan.check": "Plan check",
        "plan.no_kb": "No matching knowledge-base sections ({kb}) – the plan is not grounded in procedures",
        "plan.check_ok": "All cited sources exist in the knowledge base.",
        "plan.unknown_sources": "Unknown sources (check manually)",
        "plan.uncited": "Recommendations without a source",
        "plan.coords_warning": "The plan contains coordinates not in the database – use only the table above",
        "plan.saved": "Plan saved to",
        "plan.sources": "Sources used",
        "plan.thinking": "Creating an action plan from {n} incidents and {k} knowledge-base sections…",
    },
}

_lang = "pl"


def set_language(lang: str) -> None:
    global _lang
    _lang = lang if lang in STRINGS else "pl"


def lang() -> str:
    return _lang


def lang_name() -> str:
    return LANG_NAMES.get(_lang, "Polish")


def t(key: str, **kw) -> str:
    s = STRINGS[_lang].get(key) or STRINGS["en"].get(key) or key
    return s.format(**kw) if kw else s


def type_label(incident_type: str) -> str:
    return t(f"type.{incident_type}")
