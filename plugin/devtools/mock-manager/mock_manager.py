"""Mock-менеджер лаб для разработки плагина: API SPEC §3 в памяти и поддельная WS-консоль Lab Slot.

Ведёт себя как настоящий менеджер 0.3 (manager/ в ветке менеджера, CONTRACTS §2) там, где это видит плагин:
- авторизация Bearer + X-Moodle-Site, ошибки {"error", "message"};
- GET /api/v1/info: options ["max_duration"], features ["consoles", "observer", "resume", …] (MOCK_RESUME=0 убирает
  "resume" — так вёл себя менеджер до 0.5.1);
- один проект на студента × активность × лабу: имя проекта постоянное (<лаба>-w<номер>), node_id те же;
- неизвестное поле в теле запроса на любом уровне — 400 unsupported_field;
- у студента одна живая лаба на сайт: та же активность и lab_ref — 200 с ней, другая — 409 session_conflict
  с объектом conflict;
- GET /sessions?user_id=&instance_id= — живая сессия или последняя завершённая, 404 — если не было;
  GET /sessions?instance_id= — список по одной записи на студента (для наблюдателя);
  GET /slot-history и GET /student-directories — отчёты §2.14; список каталогов моделируется в памяти;
  GET /live-sessions — живые сессии сайта и счётчики слотов (MOCK_SLOTS, по умолчанию 8) для администратора (§2.13);
- сессия идёт queued → starting → running за ~5 с, со stage и progress; stop — stopping → stopped за ~2 с;
  options.max_duration задаёт expires_at; у failed-сессии error {"code", "retryable"};
- у запущенной сессии topology (properties нод пустые), nodes со статусами и nodes_stale, если включено;
- билеты консолей выдаёт настоящий шлюз (manager/gateway/console_gateway.py в ветке менеджера) через /internal/tickets;
- POST /api/v1/sessions/{id}/activity-tickets и feature "console-activity" (CONTRACTS §6.3): билет активности консолей
  владельца для наблюдателя у того же шлюза ({"activity": true}, без nodes);
  к остановленной ноде — 409 node_not_running (если статусы не устарели).

Лабы из Moodle (CONTRACTS §2.6 менеджера 0.5, ветка claude/determined-brown-lfgnxy):
- GET /api/v1/images — каталог образов IMAGES; info: features "images", "lab_definitions", lab_formats, limits;
- POST /api/v1/labs/validate {"lab"} — 200 {lab_def, resources, warnings} или 422 lab_invalid с problems;
- POST /api/v1/sessions с "lab" вместо "lab_ref": сессия по определению, в ней lab_def и lab_ref null.

Эталонные лабы — fixtures/*.gns3 (lab_ref = имя файла без .gns3), статусы нод — fixtures/<lab>.live.json.

Факты о нодах (CONTRACTS §2.7 менеджера 0.8, формат plugin/docs/live-state.md):
- у running-сессии features ["consoles", "facts"];
- GET /api/v1/sessions/{id}/state[?since_rev=N] — fixtures/<lab>.facts.json, ноды переведены на node_id живого проекта
  по имени, с name, status из живых статусов, collected_at; rev, generated_at, ttl FACTS_TTL; 304, если rev равен N.
  Сбор «идёт» каждые FACTS_PERIOD с: generated_at сдвигается, rev — нет (как у менеджера: время — не изменение).
  Сессия ещё не запускалась — rev 0, nodes {}, без generated_at;
- POST /api/v1/sessions/{id}/state/refresh — 202 без тела (409 session_not_running у неживой); не чаще раза в 10 с
  действительно «собирает»: rev растёт, снимок переключается между facts.json и facts-broken.json.

ISO из каталога гостя (CONTRACTS §2.12 менеджера 0.30):
- info: feature "iso"; у running-сессии с двумя и больше QEMU-нодами — features + "iso" и поле iso: все QEMU-ноды
  и источники, и приёмники;
- POST /api/v1/sessions/{id}/iso {"node_id", "requested_by_user_id"?} — 202 операция running (409 iso_not_available,
  iso_in_progress); GET /api/v1/sessions/{id}/iso/{op} — после двух опросов succeeded, приёмники — остальные QEMU-ноды;
    curl -X POST localhost:8090/mock/iso/next -d '{"error": "ISO_SOURCE_EMPTY"}'  # следующая сборка: failed

Автопроверки (CONTRACTS §2.9 менеджера 0.17):
- info: feature "purge"; POST /api/v1/purges {"instance_id"?, "user_id"?, "library_lab_id"?} — живые сессии получают
  остановку, остановленные и упавшие удаляются сразу; ответ {"workspaces", "pending"} (CONTRACTS §2.10);
  POST /api/v1/purges/reconcile {"instance_ids"} — то же для активностей не из списка с id ≤ max; пустой список — 400;
- info: feature "checks"; у running-сессии features ["consoles", "facts", "checks"];
- POST /api/v1/sessions/{id}/checks {"requested_by_user_id", "grading"?} — 202 прогон queued (неизвестное поле — 400
  unsupported_field, неизвестный код в overrides или неверные пороги — 400 invalid_request, сессия не running — 409
  session_not_running, прогон уже идёт — 409 check_in_progress с run_id); прогон идёт queued → running → done за ~4 с;
- GET …/checks — {"runs": [...]} без findings и rules; GET …/checks/{run_id} — прогон целиком, чужой — 404 check_not_found;
- результат зависит от снимка фактов сессии: верный конфиг — одна мелкая находка и одна прощённая (оценка 5),
  конфиг с ошибками (после «Обновить сейчас») — vlan_wrong со следствиями и address_missing; оценка — по grading запроса.
    curl -X POST localhost:8090/mock/checks/next -d '{"outcome": "incomplete"}'  # следующий прогон: incomplete
    curl -X POST localhost:8090/mock/checks/next -d '{"outcome": "failed"}'      # следующий прогон: failed
    curl -X POST localhost:8090/mock/checks/next -d '{"scripts": true}'          # прогоны со скриптами преподавателя
- info: feature "activity-checks" (CONTRACTS §2.9 «Описание из активности», менеджер 0.40.0): поле "checks" в
  POST /api/v1/sessions — описание активности вместо описания лабы; неподходящее (скрипт на узле, которого нет в лабе)
  лабу не останавливает: checks_error и нет "checks" в features. У сессии checks_def, checks_source, checks_error;
  POST /api/v1/checks/validate {"lab" | "lab_ref", "checks"} → {"checks_def", "warnings"} или 422 checks_invalid;
  PUT /api/v1/sessions/{id}/checks-definition {"checks": {…} | null} → {"checks_def", "checks_source"};
  checks_def прогона и прогноза — описание сессии.
    curl -X POST localhost:8090/mock/checks-definition/next -d '{"status": 422}'  # следующий PUT: checks_invalid
- POST /api/v1/forecasts {"session_ids", "grading"?, "details"?} — прогноз преподавателя (CONTRACTS §2.9a): те же
  находки, что дала бы проверка по снимку сессии, без скриптов (scripts_ignored — как у /mock/checks/next); у сессии,
  которая не дошла до running, forecast null; чужая или неизвестная — found false;

Поддельный Lab Slot слушает MOCK_SLOT_PORT: /v1/console/{project_id}/{node_id} с субпротоколами
["lab-slot", "bearer.<токен>"], отвечает приглашением "<имя ноды>#" и эхом. Команда "reload" закрывает
консоль (шлюз отдаст браузеру 4000). Остановленная нода не пускает в консоль. Режимы IOS (enable, configure terminal,
interface, router, exit, end, Ctrl+Z, Ctrl+U) меняют приглашение — для клавиатуры консоли.

Графическая консоль (CONTRACTS §2.4, §2.6, §6 менеджера): у ноды с console_type "vnc" вместо терминала экран.
- билет на такую ноду получает и владелец, и наблюдатель (readonly: true): «только просмотр» держит noVNC в браузере;
  в тело /internal/tickets для vnc-ноды добавляется "console": "vnc" (для остальных поля нет, как у менеджера);
- поддельный Lab Slot на такой ноде отдаёт сырой поток RFB 3.8 двоичными кадрами: security None, экран 320×200
  (цветные полосы и буквы VNC), на FramebufferUpdateRequest — raw-прямоугольник. Нажатие клавиши рисует цветной
  квадрат внизу, движение мыши — жёлтый перекрёстный маркер, щелчок — красный квадрат, ClientCutText — голубой;
  клиенту, который знает ExtendedDesktopSize (как noVNC), экран это объявляет и на SetDesktopSize меняет размер, как
  QEMU (картинка перерисовывается под новый размер, просьба видна в событиях как "resize");
- GET /mock/vnc/<node_id> — что дошло до экрана: счётчики и последние события (проверка без глаз).
Образ debian12-desktop каталога — с console_type "vnc"; в эталонной лабе ospf-multi-area это нода PVE1.

Преднастрой преподавателя (CONTRACTS §2.6 `setup`, менеджер 0.41.0, docs/lab-setup/README.md):
- info: features "lab_constructor" и "lab-setup", lab_formats ["gns3lab.lab/1", "gns3lab.lab/2"]; lab/2 принимает
  "segments" (мок их не проверяет и не настраивает) и "setup";
- шаги проверяются коротко: поля, id (bad_name, duplicate_name), нода есть (unknown_node), шаг по виду ноды — "run" у QEMU,
  кроме узла с uplink_port, "config" у IOL и VPCS (иначе setup_node_unsupported, чужое поле — unknown_field), timeout 1…120;
  у IOL вместо "config" — "console" (feature "setup-iol-console", менеджер 0.49.0) с timeout 1…120.
  Оболочку против семейства гостя, итоговые размеры конфигураций и сумму времени мок не проверяет;
- следующий запуск лабы с шагом "run" падает в нём: SETUP_FAILED (retryable false) и setup_error у failed-сессии;
  step — шаг с этим id или первый шаг "run":
    curl -X POST localhost:8090/mock/setup/fail-next -d '{"step": "web", "exit_code": 100, "message": "E: no nginx"}'
    (необязательно "output": {"stdout": "…", "stderr": "…"} — конец вывода шага, менеджер 0.47.0; без него — пример apt)
- 🆕 значения студента (CONTRACTS §2.6 `vars`, менеджер 0.50.0, feature "setup-vars"): lab/2 принимает "vars" — объект
  {"имя": {"type": "password" | "int" | "choice" | "node", …}}; мок проверяет имя, тип и `from` у node (ноды лабы), а
  "node": "{{var.<имя>}}" шага — как первую ноду значения; {{var.<имя>}} без такого значения — unknown_reference. Значения
  разыгрываются на рабочую копию и отдаются в "vars" ответов об одной сессии (не в списках).

Управление для ручных проверок:
    curl -X POST localhost:8090/mock/nodes/<node_id>/stop    # нода остановлена: консоль закроется
    curl -X POST localhost:8090/mock/nodes/<node_id>/start
    curl -X POST localhost:8090/mock/fail-next -d '{"code": "SLOT_START_FAILED", "retryable": true}'
    curl -X POST localhost:8090/mock/stale/on                 # статусы нод «устарели» (nodes_stale)
    curl -X POST localhost:8090/mock/stale/off
    curl -X POST localhost:8090/mock/maintenance/on -d '{"in": 60, "message": "Обновление образов"}'  # обслуживание
    curl -X POST localhost:8090/mock/maintenance/off

Режим обслуживания (CONTRACTS §2.11 менеджера 0.20): info: feature "maintenance"; GET /api/v1/maintenance; поле
maintenance у сессий, пока режим не off; POST /sessions — 503 maintenance (повтор для живой сессии — 200); в назначенное
время живые сессии останавливаются («Лаба остановлена на время технического обслуживания»), билеты консолей — 503.
    curl -X POST localhost:8090/mock/facts/nodes/<node_id>/fail -d '{"code": "timeout"}'  # сбор с ноды не удался
    curl -X POST localhost:8090/mock/facts/nodes/<node_id>/ok
    curl -X POST localhost:8090/mock/facts/stall/on           # сбор встал: generated_at стоит, через ttl — «устарели»
    curl -X POST localhost:8090/mock/facts/stall/off

Запуск — devtools/README.md.
"""
import asyncio
import hashlib
from ipaddress import ip_address
import json
import logging
import math
import os
import re
import secrets
import struct
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import ClientSession, WSMsgType, web

FIXTURES = Path(os.environ.get("MOCK_FIXTURES", Path(__file__).resolve().parents[2] / "fixtures"))
PORT = int(os.environ.get("MOCK_PORT", "8090"))
SLOT_PORT = int(os.environ.get("MOCK_SLOT_PORT", "8091"))
SECRET = os.environ.get("MOCK_SECRET", "dev-secret")
MOCK_SLOTS = int(os.environ.get("MOCK_SLOTS", "8"))  # slots counted by GET /live-sessions
SLOT_ADDRESS = os.environ.get("MOCK_SLOT_ADDRESS", "127.0.0.1")  # ключ в GW_SLOTS шлюза
CONSOLE_TOKEN = os.environ.get("MOCK_CONSOLE_TOKEN", "dev-console-token")
GW_INTERNAL_URL = os.environ.get("GW_INTERNAL_URL", "http://127.0.0.1:8080")
GW_INTERNAL_KEY = os.environ.get("GW_INTERNAL_KEY", "dev-internal-key")
GW_PUBLIC_URL = os.environ.get("GW_PUBLIC_URL", "ws://127.0.0.1:8080")
RESUME = os.environ.get("MOCK_RESUME", "1") != "0"  # менеджер 0.5.1: работа сохраняется всегда
QUEUED_FOR, STARTING_FOR, STOPPING_FOR = 1.0, 4.0, 2.0
SETUP_DEBUG_FOR = 20 * 60  # SETUP_DEBUG_MINUTES of the manager, in seconds (CONTRACTS 2.8)
FACTS_SCHEMA, FACTS_TTL, FACTS_PERIOD, FACTS_REFRESH_EVERY = "gns3lab.facts/1", 90, 30, 10  # seconds
DEFAULT_MAX_DURATION, MAX_DURATION_LIMIT = 90, 480  # minutes

log = logging.getLogger("mock-manager")
MESSAGES = {
    "queued": "Ожидание свободного слота…",
    "starting": "Запуск устройств…",
    "running": "Лаба запущена",
    "stopping": "Остановка…",
    "stopped": "Лаба остановлена",
}


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def error(status, code, message, **extra):
    return web.json_response({"error": code, "message": message, **extra}, status=status)


class Unsupported(Exception):
    pass


def check_fields(body, allowed, where=""):
    """Strict bodies like the manager (CONTRACTS §1.2): the first unknown field is an error."""
    if not isinstance(body, dict):
        raise Unsupported(where or "body")
    for key, value in body.items():
        if key not in allowed:
            raise Unsupported(where + key)
        if isinstance(allowed[key], dict):
            check_fields(value, allowed[key], f"{where}{key}.")


SESSION_FIELDS = {"user_id": 1, "launch_ip": 1, "instance_id": 1, "library_lab_id": 1, "lab_ref": 1, "lab": 1, "course_id": 1, "checks": 1,
                  "options": {"max_duration": 1, "mode": 1}, "client": {"plugin_version": 1, "moodle_release": 1}}


# Каталог образов (CONTRACTS §2.6 менеджера 0.5): у настоящего менеджера ещё файл образа, cli_prompt, qga и т. п.
# Имена портов — как у GNS3 2.2.61: iou Ethernet{adapter}/{port}, qemu Ethernet{adapter}, vpcs Ethernet0.
IMAGES = [
    {"id": "cisco-iou-l3", "title": "Cisco IOU L3 (маршрутизатор)", "kind": "iou", "category": "router",
     "symbol": ":/symbols/router.svg", "console_type": "telnet",
     "ram_mb": {"default": 1024, "min": 512, "max": 2048}, "cpus": None,
     "adapters": {"default": 2, "min": 1, "max": 4}, "port_name": "Ethernet{adapter}/{port}", "ports_per_adapter": 4},
    {"id": "cisco-iou-l2", "title": "Cisco IOU L2 (коммутатор)", "kind": "iou", "category": "switch",
     "symbol": ":/symbols/multilayer_switch.svg", "console_type": "telnet",
     "ram_mb": {"default": 1024, "min": 512, "max": 2048}, "cpus": None,
     "adapters": {"default": 1, "min": 1, "max": 4}, "port_name": "Ethernet{adapter}/{port}", "ports_per_adapter": 4},
    {"id": "debian12", "title": "Debian 12", "kind": "qemu", "category": "host",
     "symbol": ":/symbols/computer.svg", "console_type": "telnet",
     "ram_mb": {"default": 768, "min": 512, "max": 4096}, "cpus": {"default": 1, "min": 1, "max": 2},
     "adapters": {"default": 1, "min": 1, "max": 4}, "port_name": "Ethernet{adapter}", "ports_per_adapter": 1},
    {"id": "debian12-server", "title": "Debian 12 (сервер)", "kind": "qemu", "category": "server",
     "symbol": ":/symbols/server.svg", "console_type": "telnet",
     "ram_mb": {"default": 2048, "min": 1024, "max": 8192}, "cpus": {"default": 2, "min": 1, "max": 4},
     "adapters": {"default": 2, "min": 1, "max": 8}, "port_name": "Ethernet{adapter}", "ports_per_adapter": 1},
    {"id": "debian12-desktop", "title": "Debian 12 (рабочий стол)", "kind": "qemu", "category": "host",
     "symbol": ":/symbols/computer.svg", "console_type": "vnc",
     "ram_mb": {"default": 2048, "min": 1024, "max": 4096}, "cpus": {"default": 2, "min": 1, "max": 4},
     "adapters": {"default": 1, "min": 1, "max": 4}, "port_name": "Ethernet{adapter}", "ports_per_adapter": 1},
    {"id": "vpcs", "title": "VPCS", "kind": "vpcs", "category": "host",
     "symbol": ":/symbols/vpcs_guest.svg", "console_type": "telnet",
     "ram_mb": None, "cpus": None, "adapters": None, "port_name": "Ethernet{adapter}", "ports_per_adapter": 1},
]
IMAGES.extend([
    dict(next(i for i in IMAGES if i['id'] == 'debian12'), id='linux-switch', title='Linux switch',
         category='switch', capture=False, console_type='none', adapters={'default': 8, 'min': 1, 'max': 16}),
    dict(next(i for i in IMAGES if i['id'] == 'debian12'), id='lab-uplink', title='Internet',
         category='cloud', capture=False, console_type='none'),
])
for _image in IMAGES:  # Random guest interface names (CONTRACTS 2.6): the Debian guests can take them
    if _image["id"] in ("debian12", "debian12-server"):
        _image["random_ifnames"] = True
        # Additional blank disks (CONTRACTS 2.6): the numbers are the manager's
        _image["extra_disks"] = {"max": 3, "size_gb": {"default": 1, "min": 1, "max": 20}}
# The system of an image (CONTRACTS 2.6, manager 0.44.0): the catalog's own for Debian 12, the family the kind tells for the
# others, as GET /images of the lab manager gives it; a qemu image without net_config tells nothing.
for _image in IMAGES:
    _family = {"iou": "ios", "vpcs": "vpcs"}.get(_image["kind"])
    if _family:
        _image["os"] = {"family": _family}
# The card of the image (CONTRACTS 2.6, manager 0.43.0): default accounts and a word about the system, for the node card
next(i for i in IMAGES if i["id"] == "debian12").update(
    os={"family": "linux", "name": "Debian 12 (bookworm)"},
    credentials=[{"username": "root", "password": "gns3"},
                 {"username": "student", "password": "student", "note": {"ru": "может sudo", "en": "may sudo"}}],
    about={"ru": "Debian — один из старейших дистрибутивов Linux: его объявил Иэн Мёрдок 16 августа 1993 года.\n"
                 "Debian 12 «Bookworm» вышел 10 июня 2023 года.",
           "en": "Debian is one of the oldest Linux distributions: Ian Murdock announced it on 16 August 1993.\n"
                 "Debian 12 \"Bookworm\" came out on 10 June 2023."})
# The network mechanism of the guest (CONTRACTS 2.6, manager 0.45.0): net_config as it is, with the family it tells
for _id, _mechanism in (("debian12", "ifupdown"), ("debian12-server", "ifupdown"), ("debian12-desktop", "networkmanager")):
    _image = next(i for i in IMAGES if i["id"] == _id)
    _image["net_config"] = _mechanism
    _image.setdefault("os", {"family": "linux"})
LIMITS = {"max_nodes": 30, "max_memory_mb": 32768, "max_cpus": 16, "max_disk_gb": None, "images": "*"}
LAB_FORMAT = "gns3lab.lab/1"
LAB_FORMAT_2 = "gns3lab.lab/2"  # segments (not checked by the mock) and the teacher's setup steps (CONTRACTS §2.6)
SETUP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SETUP_FIELDS = {"id", "title", "node", "run", "shell", "timeout", "config", "console"}
# Проверка определения — перенос manager/lab_manager/labdef.py (ветка менеджера claude/determined-brown-lfgnxy):
# те же правила, коды и пути замечаний, хэш без title, тот же размер CT.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
MAX_LAB_BYTES, MAX_NODES, MAX_LINKS, COORD = 256 * 1024, 100, 1000, 100_000
VPCS_MEMORY_MB, OVERHEAD_MB = 32, 1024


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def is_int(value):
    return type(value) is int


def effective(node, image):
    rng = lambda key, fallback: node.get(key, image[key]["default"]) if image[key] else fallback  # noqa: E731
    return {"ram_mb": rng("ram_mb", VPCS_MEMORY_MB), "cpus": rng("cpus", 1), "adapters": rng("adapters", 1)}


def resources_of(nodes, images):
    memory = cores_qemu = iou = vpcs = 0
    for node in nodes:
        image = images[node["image"]]
        values = effective(node, image)
        memory += values["ram_mb"]
        if image["kind"] == "qemu":
            cores_qemu += values["cpus"]
        elif image["kind"] == "iou":
            iou += 1
        else:
            vpcs += 1
    return {"cores": max(2, cores_qemu + math.ceil(iou / 2) + math.ceil(vpcs / 8)),
            "memory_mb": math.ceil((memory * 1.1 + OVERHEAD_MB) / 256) * 256}


def lab_problems(lab):
    """Checks a definition like the manager. Returns (problems, normalised definition with _resources)."""
    problems = []
    images = {i["id"]: i for i in IMAGES if LIMITS["images"] == "*" or i.get("derived", {}).get("base", i["id"]) in LIMITS["images"]}

    def bad(path, code, message=""):
        problems.append({"path": path, "code": code, "message": message})

    def unknown(obj, allowed, path):
        for key in sorted(set(obj) - allowed):
            bad(f"{path}.{key}" if path else key, "unknown_field")

    if not isinstance(lab, dict):
        return [{"path": "", "code": "bad_type", "message": "object expected"}], None
    if len(canonical(lab).encode()) > MAX_LAB_BYTES:
        return [{"path": "", "code": "too_large", "message": f"max {MAX_LAB_BYTES} bytes"}], None
    lab2 = lab.get("format") == LAB_FORMAT_2
    unknown(lab, {"format", "title", "nodes", "links"} | ({"segments", "setup", "vars"} if lab2 else set()), "")
    if lab.get("format") not in (LAB_FORMAT, LAB_FORMAT_2):
        bad("format", "required" if "format" not in lab else "bad_format", LAB_FORMAT)
    title = lab.get("title", "")
    if not isinstance(title, str) or len(title) > 200:
        bad("title", "bad_type", "string up to 200 characters")
    nodes, links = lab.get("nodes"), lab.get("links", [])
    if not isinstance(nodes, list) or not nodes:
        bad("nodes", "required" if nodes is None else "bad_type", "non-empty list")
        return problems, None
    if not isinstance(links, list):
        bad("links", "bad_type", "list")
        links = []
    max_nodes = min(MAX_NODES, LIMITS["max_nodes"])
    if len(nodes) > max_nodes:
        bad("nodes", "too_many_nodes", f"max {max_nodes}")
    if len(links) > MAX_LINKS:
        bad("links", "too_large", f"max {MAX_LINKS} links")
    out_nodes, by_name = [], {}
    for i, node in enumerate(nodes[:MAX_NODES]):
        path = f"nodes[{i}]"
        if not isinstance(node, dict):
            bad(path, "bad_type", "object expected")
            continue
        unknown(node, {"name", "image", "x", "y", "ram_mb", "cpus", "adapters", "random_ifnames", "disks"}, path)
        out, ok = {}, True
        name = node.get("name")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            bad(f"{path}.name", "required" if name is None else "bad_name", NAME_RE.pattern)
            ok = False
        elif name in by_name:
            bad(f"{path}.name", "duplicate_name", name)
            ok = False
        image_id = node.get("image")
        image = images.get(image_id) if isinstance(image_id, str) else None
        if image_id is None:
            bad(f"{path}.image", "required")
        elif image is None:
            known = any(i["id"] == image_id for i in IMAGES)
            bad(f"{path}.image", "image_not_allowed" if known else "unknown_image", str(image_id)[:64])
        for axis in ("x", "y"):
            value = node.get(axis, 0)
            if not is_int(value) or not -COORD <= value <= COORD:
                bad(f"{path}.{axis}", "out_of_range", f"integer -{COORD}..{COORD}")
            else:
                out[axis] = value
        if image is not None:
            for key in ("ram_mb", "cpus", "adapters"):
                if key not in node:
                    continue
                rng, value = image[key], node[key]
                if rng is None:
                    bad(f"{path}.{key}", "unknown_field", f"{image['id']} has no {key}")
                elif not is_int(value) or not rng["min"] <= value <= rng["max"]:
                    bad(f"{path}.{key}", "out_of_range", f"{rng['min']}..{rng['max']}")
                else:
                    out[key] = value
        if "random_ifnames" in node:
            value = node["random_ifnames"]
            if type(value) is not bool:
                bad(f"{path}.random_ifnames", "bad_type", "boolean")
            elif value and image is not None and not image.get("random_ifnames"):
                bad(f"{path}.random_ifnames", "unsupported_image", f"{image['id']} cannot rename its interfaces")
            elif value:
                out["random_ifnames"] = True
        if node.get("disks") != [] and "disks" in node:
            value, spec = node["disks"], (image or {}).get("extra_disks")
            if not isinstance(value, list):
                bad(f"{path}.disks", "bad_type", "list")
            elif image is not None and not spec:
                bad(f"{path}.disks", "unsupported_image", f"{image['id']} takes no additional disks")
            elif spec and len(value) > spec["max"]:
                bad(f"{path}.disks", "out_of_range", f"max {spec['max']} disks")
            elif spec:
                rng, sizes = spec["size_gb"], []
                for j, disk in enumerate(value):
                    size = disk.get("size_gb") if isinstance(disk, dict) else None
                    if not is_int(size) or not rng["min"] <= size <= rng["max"]:
                        bad(f"{path}.disks[{j}].size_gb", "out_of_range", f"{rng['min']}..{rng['max']}")
                    else:
                        sizes.append({"size_gb": size})
                if len(sizes) == len(value):
                    out["disks"] = sizes
        if ok and image is not None:
            out = {"name": name, "image": image["id"], **out}
            by_name[name] = out
            out_nodes.append(out)
    out_links, used = [], set()
    for i, link in enumerate(links[:MAX_LINKS]):
        path = f"links[{i}]"
        if not isinstance(link, dict):
            bad(path, "bad_type", "object expected")
            continue
        unknown(link, {"a", "b"}, path)
        ends = []
        for side in ("a", "b"):
            ep, epath = link.get(side), f"{path}.{side}"
            if not isinstance(ep, dict):
                bad(epath, "required" if ep is None else "bad_type")
                continue
            unknown(ep, {"node", "adapter", "port"}, epath)
            node_name, adapter, port = ep.get("node"), ep.get("adapter", 0), ep.get("port", 0)
            target = by_name.get(node_name) if isinstance(node_name, str) else None
            if target is None:
                if not any(isinstance(n, dict) and n.get("name") == node_name for n in nodes):
                    bad(f"{epath}.node", "unknown_node", str(node_name)[:80])
                continue
            image = images[target["image"]]
            adapters, per = effective(target, image)["adapters"], image["ports_per_adapter"]
            if not (is_int(adapter) and is_int(port) and 0 <= adapter < adapters and 0 <= port < per):
                bad(epath, "bad_port", f"adapter 0..{adapters - 1}, port 0..{per - 1}")
                continue
            key = (node_name, adapter, port)
            if key in used:
                bad(epath, "port_in_use", f"{node_name} {adapter}/{port}")
                continue
            used.add(key)
            ends.append({"node": node_name, "adapter": adapter, "port": port})
        if len(ends) == 2:
            if ends[0]["node"] == ends[1]["node"]:
                bad(path, "self_link", ends[0]["node"])
            else:
                out_links.append({"a": ends[0], "b": ends[1]})
    specs = vars_problems(lab.get("vars", {}) if lab2 else {}, by_name, bad)
    setup = setup_problems(lab.get("setup", []) if lab2 else [], by_name, images, bad, specs)
    if problems:
        return problems, None
    resources = resources_of(out_nodes, images)
    if LIMITS["max_memory_mb"] is not None and resources["memory_mb"] > LIMITS["max_memory_mb"]:
        bad("nodes", "limit_exceeded", f"memory {resources['memory_mb']} > {LIMITS['max_memory_mb']} MiB")
    if LIMITS["max_cpus"] is not None and resources["cores"] > LIMITS["max_cpus"]:
        bad("nodes", "limit_exceeded", f"cores {resources['cores']} > {LIMITS['max_cpus']}")
    if problems:
        return problems, None
    normal = {"format": LAB_FORMAT, "title": title, "nodes": out_nodes, "links": out_links, "_resources": resources}
    if lab2:
        normal.update(format=LAB_FORMAT_2, segments=lab.get("segments") or [])
        if setup:
            normal["setup"] = setup
        if specs:
            normal["vars"] = specs
    return [], normal


VAR_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
VAR_RE = re.compile(r"\{\{var\.([a-z][a-z0-9_]{0,31})\}\}")
VAR_TYPES = {"password": {"type", "length", "charset"}, "int": {"type", "min", "max"}, "choice": {"type", "from"},
             "node": {"type", "from"}}


def vars_problems(raw, by_name, bad):
    """The values of the student (CONTRACTS 2.6 `vars`), a small part of the manager's check (labvars.py)."""
    if not isinstance(raw, dict):
        bad("vars", "bad_type", "object")
        return {}
    out = {}
    for name, spec in sorted(raw.items()):
        path = f"vars.{name[:40]}"
        if not VAR_NAME_RE.fullmatch(name):
            bad(path, "bad_name", VAR_NAME_RE.pattern)
        elif not isinstance(spec, dict) or spec.get("type") not in VAR_TYPES:
            bad(f"{path}.type", "out_of_range", ", ".join(VAR_TYPES))
        elif set(spec) - VAR_TYPES[spec["type"]]:
            bad(f"{path}.{sorted(set(spec) - VAR_TYPES[spec['type']])[0]}", "unknown_field")
        elif spec["type"] == "node" and not (isinstance(spec.get("from"), list) and spec["from"]
                                             and all(x in by_name for x in spec["from"])):
            bad(f"{path}.from", "unknown_node", "nodes of the lab")
        else:
            out[name] = dict({"length": 10, "charset": "alnum"} if spec["type"] == "password" else {}, **spec)
    return out


def draw_vars(specs):
    """Values of a new workspace (labvars.generate of the manager)."""
    out = {}
    for name, spec in sorted((specs or {}).items()):
        if spec["type"] == "password":
            out[name] = "".join(secrets.choice("abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789")
                                for _ in range(spec.get("length", 10)))
        elif spec["type"] == "int":
            out[name] = str(spec["min"] + secrets.randbelow(spec["max"] - spec["min"] + 1))
        else:
            out[name] = secrets.choice(spec["from"])
    return out or None


def setup_problems(steps, by_name, images, bad, specs=None):
    """The teacher's setup steps, a small part of the manager's check (labsetup.py): fields, ids, the node and its kind.

    Not checked here: shell against the guest family, sizes of the final IOL and VPCS configurations, the sum of the
    time limits. Returns the normalised steps (timeout of a run step filled in)."""
    if not isinstance(steps, list):
        bad("setup", "bad_type", "list")
        return []
    if len(steps) > 30:
        bad("setup", "out_of_range", "max 30 steps")
    out, ids = [], set()
    for i, step in enumerate(steps):
        path = f"setup[{i}]"
        if not isinstance(step, dict):
            bad(path, "bad_type", "object expected")
            continue
        for key in sorted(set(step) - SETUP_FIELDS):
            bad(f"{path}.{key}", "unknown_field")
        sid = step.get("id")
        if sid is None:
            bad(f"{path}.id", "required")
        elif not isinstance(sid, str) or not SETUP_ID_RE.fullmatch(sid):
            bad(f"{path}.id", "bad_name", SETUP_ID_RE.pattern)
        elif sid in ids:
            bad(f"{path}.id", "duplicate_name", sid)
        ids.add(sid)
        title = step.get("title")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
            bad(f"{path}.title", "required" if title is None else "out_of_range", "1..120 characters")
        for field in ("run", "config", "console"):
            for name in VAR_RE.findall(step.get(field) or "") if isinstance(step.get(field), str) else []:
                if name not in (specs or {}):
                    bad(f"{path}.{field}", "unknown_reference", f"{{{{var.{name}}}}}")
        value = VAR_RE.fullmatch(step["node"]) if isinstance(step.get("node"), str) else None
        if value is not None:
            spec = (specs or {}).get(value[1])
            if spec is None or spec["type"] != "node":
                bad(f"{path}.node", "unknown_reference" if spec is None else "bad_type", step["node"])
                continue
        node = by_name.get(spec["from"][0] if value is not None else step.get("node")) \
            if isinstance(step.get("node"), str) else None
        if step.get("node") is None:
            bad(f"{path}.node", "required")
            continue
        if node is None:
            bad(f"{path}.node", "unknown_node", str(step.get("node"))[:80])
            continue
        image = images[node["image"]]
        kind = "run" if image["kind"] == "qemu" and "uplink_port" not in image else (
            "config" if image["kind"] in ("iou", "vpcs") else None)
        if kind is None:
            bad(f"{path}.node", "setup_node_unsupported", node["name"])
            continue
        if kind == "config" and image["kind"] == "iou" and "console" in step:
            kind = "console"  # Lines typed into the console of IOL, with a time limit
        other = {"config", "console"} if kind == "run" else {"run", "shell", "config"} if kind == "console" else {
            "run", "shell", "timeout", "console"}
        for key in sorted(other & set(step)):
            bad(f"{path}.{key}", "unknown_field", f"not for {image['kind']}")
        if not isinstance(step.get(kind), str) or not step[kind].strip():
            bad(f"{path}.{kind}", "required")
        if kind in ("run", "console"):
            timeout = step.get("timeout", 60)
            if not is_int(timeout) or not 1 <= timeout <= 120:
                bad(f"{path}.timeout", "out_of_range", "1..120")
            if kind == "run" and step.get("shell") not in (None, "sh", "routeros"):
                bad(f"{path}.shell", "shell_mismatch", str(step.get("shell")))
            fields = SETUP_FIELDS - {"config", "console"} | {kind}
            out.append({**{k: v for k, v in step.items() if k in fields}, "timeout": timeout})
        else:
            out.append({k: v for k, v in step.items() if k in ("id", "title", "node", "config")})
    return out


def lab_hash(normal):
    """sha256 of the normalised definition without its title and without the mock's own fields."""
    body = {k: v for k, v in normal.items() if k != "title" and not k.startswith("_")}
    return "sha256:" + hashlib.sha256(canonical(body).encode()).hexdigest()


def lab_document(normal, lab_def):
    """The .gns3-like document the slot would report for a lab built from a definition."""
    images = {i["id"]: i for i in IMAGES}
    ids = {n["name"]: str(uuid.uuid5(uuid.NAMESPACE_URL, lab_def + "/" + n["name"])) for n in normal["nodes"]}
    nodes = []
    for n in normal["nodes"]:
        image = images[n["image"]]
        ports = []
        for adapter in range(effective(n, image)["adapters"]):
            for port in range(image["ports_per_adapter"]):
                name = image["port_name"].replace("{adapter}", str(adapter)).replace("{port}", str(port))
                short = "e" + name[8:] if name.startswith("Ethernet") else name
                ports.append({"adapter_number": adapter, "port_number": port, "name": name, "short_name": short})
        nodes.append({"node_id": ids[n["name"]], "name": n["name"], "node_type": image["kind"],
                      "symbol": image["symbol"], "console_type": image["console_type"], "x": n["x"], "y": n["y"],
                      "width": 60, "height": 45, "ports": ports, "properties": {}})
    links = [{"link_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{lab_def}/link/{i}")),
              "nodes": [{"node_id": ids[e["node"]], "adapter_number": e["adapter"], "port_number": e["port"]}
                        for e in (link["a"], link["b"])]}
             for i, link in enumerate(normal["links"])]
    return {"name": normal["title"], "topology": {"nodes": nodes, "links": links, "drawings": []}}


def load_labs():
    labs = {}
    for path in sorted(FIXTURES.glob("*.gns3")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        live = path.with_suffix(".live.json")
        statuses = json.loads(live.read_text(encoding="utf-8")).get("node_status", {}) if live.exists() else {}
        facts = {}
        for variant, suffix in (("ok", ".facts.json"), ("broken", ".facts-broken.json")):
            file = path.with_name(path.stem + suffix)
            if file.exists():
                facts[variant] = json.loads(file.read_text(encoding="utf-8"))
        labs[path.stem] = {"doc": doc, "statuses": statuses, "facts": facts}
    return labs


class Session:
    def __init__(self, site, user_id, instance_id, lab_ref, course_id, max_duration, fail=None, lab_def=None):
        self.id = "s-" + secrets.token_hex(8)
        self.mode = None
        self.launch_ip = None
        self.library_lab_id = None
        self.definition = None
        self.capture = None
        self.node_statuses = {}
        self.site, self.user_id, self.instance_id, self.lab_ref = site, user_id, instance_id, lab_ref
        self.lab_def = lab_def  # sha256:… for a lab from Moodle, then lab_ref is None
        self.key = lab_def or lab_ref  # key in Manager.labs
        self.workspace = 0  # number of the student's project, set by the manager
        self.course_id = course_id
        self.max_duration = max_duration * 60
        self.fail = fail  # {"code", "retryable"}: the session fails half way through starting
        self.project_id = str(uuid.uuid4())
        self.created = time.time()
        self.stop_requested = None
        self.stopped_by_teacher = False
        self.facts_rev = 1  # rev of the facts once the lab runs; 0 is reported before that
        self.facts_variant = "ok"  # fixture shown: ok or broken, switched by a refresh
        self.facts_refreshed = None  # time of the last refresh that really collected
        self.check_runs = []  # check runs of the session (CONTRACTS §2.9), oldest first
        self.checks = None  # gns3lab.checks/1 of the activity (CONTRACTS §2.9, activity checks), None: the lab's
        self.checks_def = None
        self.checks_error = None
        self.setup_error = None  # CONTRACTS 2.3: {step, node, exit_code, message, output?} of a failed setup step
        self.setup_debug = False  # CONTRACTS 2.8: an authoring run with a failed step stays running (stage setup_debug)

    def status(self):
        return self.state()[0]

    def state(self):
        """(status, stage, progress or None)."""
        now = time.time()
        if self.stop_requested is not None:
            if now - self.stop_requested >= STOPPING_FOR:
                # A debug run ends as the failed setup it is (CONTRACTS 2.8)
                return ("failed", "failed", None) if self.setup_debug else ("stopped", "stopped", None)
            return "stopping", "lab_stop", None
        age = now - self.created
        if age < QUEUED_FOR:
            return "queued", "wait_slot", None
        if age < QUEUED_FOR + STARTING_FOR:
            part = (age - QUEUED_FOR) / STARTING_FOR
            if self.fail and part >= 0.5:
                return ("running", "setup_debug", None) if self.setup_debug else ("failed", "failed", None)
            if part < 0.4:
                return "starting", "ct_start", None
            return "starting", "lab_wait", int((part - 0.4) / 0.6 * 100)
        if self.fail and self.setup_debug:
            if age > QUEUED_FOR + STARTING_FOR + SETUP_DEBUG_FOR:
                return "failed", "failed", None
            return "running", "setup_debug", None
        if self.fail:
            return "failed", "failed", None
        if age > QUEUED_FOR + STARTING_FOR + self.max_duration:
            return "stopped", "stopped", None
        return "running", "ready", None

    @property
    def started(self):
        return self.created + QUEUED_FOR + STARTING_FOR


class Manager:
    def __init__(self):
        self.labs = load_labs()
        self.sessions: list[Session] = []
        self.started_nodes = {}
        self.shutdown_errors = {}
        self.iso_ops = {}  # operation id -> {"sid", "source", "targets", "polls", "error"}
        self.iso_next_error = None
        self.shutdown_supported = True
        self.student_directories: set[tuple[str, int]] = set()  # Site and user, modelling CephFS.
        self.workspaces: dict = {}  # (site, user, activity, lab) -> project number
        self.workspace_vars: dict = {}  # project number -> the values of the student drawn for it (CONTRACTS 2.6 vars)
        self.stopped_nodes: set[str] = set()
        self.fail_next = None
        self.setup_fail_next = None  # the next start of a lab with a run step fails in it: /mock/setup/fail-next
        self.check_next = None  # "incomplete" or "failed": the outcome of the next check run
        self.check_scripts = False  # the next runs have the teacher's scripts (result.scripts), /mock/checks/next
        self.checks_definition_next = None  # the next PUT …/checks-definition answers this status, /mock/checks-definition/next
        self.capture_fail = os.environ.get('MOCK_CAPTURE_FAIL') == '1'
        self.stale = False
        self.fact_errors: dict = {}  # node_id -> (code, since): the collection from the node fails
        self.fact_changes = 0  # changes of fact_errors: they move rev of every session
        self.facts_stalled = None  # time the collection stopped, None while it works
        self.maintenance = None  # {"starts_at", "announced_at", "message"} while maintenance mode is on

    def maintenance_state(self):
        """The maintenance object (CONTRACTS 2.11) or None; stops every live session once it starts."""
        mt = self.maintenance
        if mt is None:
            return None
        now = time.time()
        if now < mt["starts_at"]:
            phase = "announced"
        else:
            for s in self.sessions:
                if s.stop_requested is None and s.status() not in ("stopped", "failed"):
                    s.stop_requested = now
                    s.stopped_by_maintenance = True
            phase = "draining" if any(s.status() not in ("stopped", "failed") for s in self.sessions) else "active"
        return {"state": phase, "starts_at": iso(mt["starts_at"]), "announced_at": iso(mt["announced_at"]),
                "message": mt["message"]}

    def live(self, site, user_id, library_lab_id=None):
        return next((s for s in self.sessions if s.site == site and s.user_id == user_id and s.library_lab_id == library_lab_id
                     and s.status() not in ("stopped", "failed")), None)

    def latest(self, site, user_id, instance_id):
        mine = [s for s in self.sessions if (s.site, s.user_id, s.instance_id) == (site, user_id, instance_id)]
        return mine[-1] if mine else None

    def node_status(self, lab, node_id):
        if node_id in self.stopped_nodes:
            return "stopped"
        return lab["statuses"].get(node_id, "started")

    def observe(self, s):
        if s.mode == 'authoring' and s.status() == 'running':
            s.node_statuses = {n['name']: self.node_status(self.labs[s.key], n['node_id'])
                               for n in self.labs[s.key]['doc']['topology']['nodes']}
            self.started_nodes.setdefault(s.workspace, set()).update(name for name, status in s.node_statuses.items()
                                                                    if status == 'started')

    def summary(self, s):
        maintenance = self.maintenance_state()  # First: from its start it stops the session
        self.observe(s)
        status, stage, progress = s.state()
        message = MESSAGES.get(status, "Лаба не запустилась")
        if stage == "setup_debug":
            message = "Преднастрой не прошёл: лаба оставлена для отладки"
        if status in ("stopping", "stopped") and s.stopped_by_teacher:
            message = "Лаба остановлена преподавателем"
        if status == "stopped" and getattr(s, "stopped_by_maintenance", False):
            message = "Лаба остановлена на время технического обслуживания"
        body = {
            "schema": "gns3lab.session/1",
            "session_id": s.id,
            "lab_ref": s.lab_ref,
            "lab_def": s.lab_def,
            "status": status,
            "stage": stage,
            "status_message": message + (f" {progress}%" if progress is not None else ""),
            "error": dict(s.fail) if status == "failed" else None,
            "started_at": iso(s.started) if status in ("running", "stopping", "stopped") else None,
            "expires_at": iso(s.started + (SETUP_DEBUG_FOR if s.setup_debug else s.max_duration))
            if status in ("running", "stopping") else None,
        }
        if progress is not None:
            body["progress"] = progress
        if status in ("starting", "running", "stopping"):
            body["slot_vmid"] = 9000 + s.workspace % 1000  # CONTRACTS 2.3: VMID of the slot CT
        if maintenance:
            body["maintenance"] = maintenance
        body["checks_def"] = s.checks_def  # CONTRACTS 2.3: the description the session is checked by
        body["checks_source"] = "activity" if s.checks is not None or s.checks_error else "lab"
        if s.checks_error:
            body["checks_error"] = s.checks_error
        if (status == "failed" or stage == "setup_debug") and s.setup_error:
            body["setup_error"] = dict(s.setup_error)
        if s.mode:
            body['mode'] = s.mode
            body['capture_nodes'] = [] if stage == 'setup_debug' else [
                {'name': n['name'], 'status': s.node_statuses.get(n['name'], 'unknown')}
                for n in (s.definition or {}).get('nodes', [])
                if n['name'] in self.started_nodes.get(s.workspace, set())
                and next((i for i in IMAGES if i['id'] == n['image']), {}).get('kind') == 'qemu'
                and next((i for i in IMAGES if i['id'] == n['image']), {}).get('capture') is not False]
        return body

    def present(self, s):
        body = self.summary(s)
        if self.workspace_vars.get(s.workspace):
            body["vars"] = dict(self.workspace_vars[s.workspace])  # CONTRACTS 2.3: only about one session
        status = body["status"]
        body["features"] = (["consoles", "facts"] + ([] if s.checks_error else ["checks"])) if status == "running" else []
        if status == "running":
            lab = self.labs[s.key]
            doc = json.loads(json.dumps(lab["doc"]))
            doc["name"] = f"{s.lab_ref or 'lab-' + s.lab_def[7:15]}-w{s.workspace}"
            for n in doc["topology"]["nodes"]:
                n["properties"] = {}  # как у настоящего менеджера: внутреннее слота не уходит наружу
                n.pop("console", None)
            body["topology"] = {"name": doc["name"], "topology": doc["topology"]}
            body["nodes"] = {
                n["node_id"]: {
                    "status": self.node_status(lab, n["node_id"]),
                    "console_type": n.get("console_type") if n.get("console_type") in ("telnet", "vnc") else "none",
                }
                for n in doc["topology"]["nodes"]
            }
            if self.stale:
                body["nodes_stale"] = True
            qemu = [n["node_id"] for n in doc["topology"]["nodes"] if n.get("node_type") == "qemu"]
            if len(qemu) >= 2:
                body["features"].append("iso")
                body["iso"] = {"sources": sorted(qemu), "targets": qemu}
        return body

    def facts(self, s):
        """The gns3lab.facts/1 snapshot of a session (CONTRACTS §2.7), like build_state of the manager."""
        lab = self.labs[s.key]
        now = time.time()
        if not lab["facts"] or now < s.started or s.fail:
            return {"schema": FACTS_SCHEMA, "rev": 0, "ttl": FACTS_TTL, "nodes": {}}
        # The slot collects every FACTS_PERIOD seconds while the lab runs and the collection is not stalled.
        end = min(x for x in (now, s.stop_requested, self.facts_stalled) if x is not None)
        generated = s.started + max(0, (end - s.started) // FACTS_PERIOD) * FACTS_PERIOD
        if s.facts_refreshed and s.facts_refreshed <= end:
            generated = max(generated, s.facts_refreshed)
        fixture = lab["facts"].get(s.facts_variant) or lab["facts"]["ok"]
        names = {n["node_id"]: n["name"] for n in lab["doc"]["topology"]["nodes"]}  # reference project
        live = {n["name"]: n["node_id"] for n in lab["doc"]["topology"]["nodes"]}  # running project
        running = s.status() == "running"
        nodes = {}
        for ref_id, facts in fixture["nodes"].items():
            node_id = live.get(names.get(ref_id))
            if node_id is None:
                continue
            node = json.loads(json.dumps(facts))
            node["name"] = names[ref_id]
            node["status"] = self.node_status(lab, node_id) if running else "stopped"
            node["collected_at"] = iso(generated)
            if node_id in self.fact_errors:
                code, since = self.fact_errors[node_id]
                node["error"] = {"code": code, "message": "mock: collection failed"}
                node["collected_at"] = iso(min(since, generated))
            nodes[node_id] = node
        return {"schema": FACTS_SCHEMA, "rev": s.facts_rev + self.fact_changes, "generated_at": iso(generated),
                "ttl": FACTS_TTL, "nodes": nodes}

    def node_name(self, node_id):
        for lab in self.labs.values():
            for n in lab["doc"]["topology"]["nodes"]:
                if n["node_id"] == node_id:
                    return n["name"], lab
        return None, None

    def node_console(self, node_id):
        """console_type of a node in the lab documents: telnet, vnc, or none for everything else."""
        for lab in self.labs.values():
            for n in lab["doc"]["topology"]["nodes"]:
                if n["node_id"] == node_id:
                    return n.get("console_type") if n.get("console_type") in ("telnet", "vnc") else "none"
        return "none"


def site_of(request):
    site = request.headers.get("X-Moodle-Site", "").rstrip("/")
    if not site or request.headers.get("Authorization") != f"Bearer {SECRET}":
        raise web.HTTPUnauthorized(text=json.dumps({"error": "unauthorized", "message": "Invalid credentials"}),
                                   content_type="application/json")
    return site


async def info(request):
    site_of(request)
    features = ["consoles", "observer", "images", "lab_definitions", "image_capture", "checks", "check-scripts", "check-script-needs", "forecast", "activity-checks", "purge", "maintenance", "random_ifnames", "extra_disks", "iso", "live-sessions", "slot-history", "student-directories", "slot-history-users", "console-activity", "lab_constructor", "lab-setup", "setup-iol-console", "setup-vars"] + (["resume"] if RESUME else [])
    return web.json_response({"schema": "gns3lab.info/1", "version": "0.14.0-mock",
                              "session_schemas": ["gns3lab.session/1"], "options": ["max_duration", "mode"],
                              "features": features, "lab_formats": [LAB_FORMAT, LAB_FORMAT_2], "limits": LIMITS})


async def maintenance(request):
    site_of(request)
    return web.json_response({"schema": "gns3lab.maintenance/1",
                              **(request.app["m"].maintenance_state() or {"state": "off"})})


async def mock_maintenance(request):
    m: Manager = request.app["m"]
    if request.match_info["mode"] == "off":
        m.maintenance = None
        return web.json_response({"state": "off"})
    body = await request.json() if request.can_read_body else {}
    now = time.time()
    m.maintenance = {"starts_at": now + float(body.get("in", 300)), "announced_at": now,
                     "message": str(body.get("message", ""))[:500]}
    return web.json_response(m.maintenance_state())


async def images(request):
    site_of(request)
    allowed = LIMITS["images"]
    return web.json_response({"images": [i for i in IMAGES if allowed == "*" or i.get("derived", {}).get("base", i["id"]) in allowed]})


async def validate_lab(request):
    site_of(request)
    try:
        body = await read_body(request, {"lab": 1})
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    except json.JSONDecodeError:
        return error(400, "invalid_request", "Body is not JSON")
    problems, normal = lab_problems(body.get("lab"))
    if problems:
        return error(422, "lab_invalid", f"{len(problems)} problem(s) in the lab", problems=problems)
    return web.json_response({"lab_def": lab_hash(normal), "resources": normal["_resources"], "warnings": []})


async def read_body(request, allowed):
    """JSON body checked like the manager does; an empty body is an empty object."""
    raw = await request.text()
    body = json.loads(raw) if raw.strip() else {}
    check_fields(body, allowed)
    return body


async def list_labs(request):
    site_of(request)
    m: Manager = request.app["m"]
    return web.json_response([{"lab_ref": ref, "title": lab["doc"].get("name", ref), "description": ""}
                              for ref, lab in m.labs.items() if not ref.startswith("sha256:")])


async def lab_topology(request):
    site_of(request)
    ref = request.match_info["ref"]
    lab = None if ref.startswith("sha256:") else request.app["m"].labs.get(ref)
    return web.json_response(lab["doc"]) if lab else error(404, "lab_not_found", "Unknown lab_ref")


async def find_session(request):
    site = site_of(request)
    m: Manager = request.app["m"]
    try:
        if 'library_lab_id' in request.query:
            library = int(request.query['library_lab_id'])
            user = int(request.query['user_id'])
            sessions = [s for s in m.sessions if s.site == site and s.user_id == user and s.library_lab_id == library]
            return web.json_response(m.present(sessions[-1])) if sessions else error(404, 'session_not_found', 'No authoring session')
        instance_id = int(request.query["instance_id"])
        user_id = int(request.query["user_id"]) if "user_id" in request.query else None
    except (KeyError, ValueError):
        return error(400, "invalid_request", "Invalid fields: user_id, instance_id")
    if user_id is None:
        # Observer page: one entry per student, the live session or the last one.
        users = {s.user_id for s in m.sessions if (s.site, s.instance_id) == (site, instance_id)}
        rows = []
        for user in sorted(users):
            live = m.live(site, user)
            rows.append(live if live and live.instance_id == instance_id else m.latest(site, user, instance_id))
        return web.json_response([dict(m.summary(s), user_id=s.user_id) for s in rows])
    s = m.latest(site, user_id, instance_id)
    return web.json_response(m.present(s)) if s else error(404, "session_not_found", "No session")


async def live_sessions(request):
    """CONTRACTS 2.13: live sessions of the site for its administrator; the mock has MOCK_SLOTS slots, all its own."""
    site = site_of(request)
    m: Manager = request.app["m"]
    rows = [s for s in m.sessions if s.site == site and s.status() not in ("stopped", "failed")]
    bodies = [dict(m.summary(s), user_id=s.user_id, instance_id=None if s.mode else s.instance_id,
                   course_id=s.course_id, library_lab_id=s.library_lab_id, created_at=iso(s.created)) for s in rows]
    bodies.sort(key=lambda b: (b.get("slot_vmid") is None, b.get("slot_vmid") or 0, b["created_at"]))
    busy = sum("slot_vmid" in b for b in bodies)
    return web.json_response({"schema": "gns3lab.live_sessions/1",
                              "slots": {"total": MOCK_SLOTS, "free": max(MOCK_SLOTS - busy, 0), "unavailable": 0},
                              "sessions": bodies})


async def slot_history(request):
    site = site_of(request)
    try:
        limit = int(request.query.get("limit", 50))
        offset = int(request.query.get("offset", 0))
        if not (1 <= limit <= 100 and 0 <= offset <= 2**31 - 1):
            raise ValueError()
        users = None
        if request.method == "POST":
            body = await read_body(request, {"user_ids": 1})
            user_ids = body.get("user_ids")
            if not isinstance(user_ids, list) or len(user_ids) > 100000 or any(
                type(user_id) is not int or not 1 <= user_id <= 2**63 - 1 for user_id in user_ids
            ):
                raise ValueError()
            users = set(user_ids)
    except (Unsupported, ValueError):
        return error(400, "invalid_request", "Invalid history page or user IDs")
    now = time.time()
    m: Manager = request.app["m"]
    sessions = [s for s in m.sessions if s.site == site and (users is None or s.user_id in users) and s.started <= now
                and (not s.fail or s.setup_debug) and (s.stop_requested is None or s.stop_requested >= s.started)]
    sessions.sort(key=lambda s: (s.started, s.id), reverse=True)
    return web.json_response({"total": len(sessions), "sessions": [
        {"session_id": s.id, "user_id": s.user_id, "instance_id": None if s.mode else s.instance_id,
         "course_id": s.course_id, "library_lab_id": s.library_lab_id, "lab_ref": s.lab_ref, "lab_def": s.lab_def, "mode": s.mode,
         "slot_vmid": 9000 + s.workspace % 1000, "started_at": iso(s.started), "launch_ip": s.launch_ip,
         "status": s.state()[0], "stage": s.state()[1]}
        for s in sessions[offset:offset + limit]
    ]})


async def student_directories(request):
    site = site_of(request)
    m: Manager = request.app["m"]
    return web.json_response({"directories": [
        {"student_key": f"main-{userid}", "user_id": userid, "logical_bytes": 0}
        for owner_site, userid in sorted(m.student_directories) if owner_site == site
    ]})


async def create_session(request):
    site = site_of(request)
    m: Manager = request.app["m"]
    try:
        body = await read_body(request, SESSION_FIELDS)
        launch_ip = body.get("launch_ip")
        if launch_ip is not None:
            if not isinstance(launch_ip, str) or "%" in launch_ip:
                raise ValueError("Invalid launch IP")
            launch_ip = str(ip_address(launch_ip))
        mode = (body.get('options') or {}).get('mode')
        if mode not in (None, 'authoring'):
            raise ValueError('Unknown mode')
        authoring = mode == 'authoring'
        library = int(body['library_lab_id']) if authoring else None
        if (authoring and ('instance_id' in body or 'lab' not in body or library <= 0)) or (not authoring and 'library_lab_id' in body):
            raise ValueError('Invalid authoring identity')
        user_id, instance_id = int(body['user_id']), -library if authoring else int(body['instance_id'])
        if ("lab_ref" in body) == ("lab" in body):
            raise KeyError("lab_ref or lab")
        lab_ref = str(body["lab_ref"]) if "lab_ref" in body else None
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
        return error(400, "invalid_request", "Invalid fields: user_id, instance_id, lab_ref or lab")
    if authoring and any(x.capture and x.capture['state'] == 'running' for x in m.sessions
                         if x.site == site and x.user_id == user_id and x.library_lab_id == library):
        return error(409, 'capture_in_progress', 'Workspace capture is running')
    lab_def = None
    if lab_ref is None:
        problems, normal = lab_problems(body["lab"])
        if problems:
            return error(422, "lab_invalid", f"{len(problems)} problem(s) in the lab", problems=problems)
        lab_def = lab_hash(normal)
        m.labs.setdefault(lab_def, {"doc": lab_document(normal, lab_def), "statuses": {}, "facts": {},
                                    "vars": normal.get("vars")})
    if authoring and "checks" in body:
        return error(400, "invalid_request", "An authoring session has no activity and no checks of one")
    live = m.live(site, user_id, library)
    if live:
        if (live.instance_id, live.key) != (instance_id, lab_def or lab_ref):
            return error(409, "session_conflict", "У студента уже запущена другая лаба; сначала остановите её",
                         conflict={"instance_id": live.instance_id, "course_id": live.course_id,
                                   "lab_ref": live.lab_ref, "lab_def": live.lab_def, "status": live.status()})
        if body.get("checks") is not None and not checks_problems(m, live.key, body["checks"]):
            live.checks, live.checks_def, live.checks_error = body["checks"], checks_hash(body["checks"]), None
        return web.json_response(m.present(live), status=200)
    if m.maintenance_state():
        return error(503, "maintenance", "Идёт техническое обслуживание: запуск лаб временно недоступен",
                     maintenance=m.maintenance_state())
    if lab_ref is not None and lab_ref not in m.labs:
        return error(404, "lab_not_found", "Unknown lab_ref")
    requested = (body.get("options") or {}).get("max_duration") or 0
    max_duration = min(int(requested or 240), 240) if authoring else (min(int(requested), MAX_DURATION_LIMIT) if requested else DEFAULT_MAX_DURATION)
    s = Session(site, user_id, instance_id, lab_ref, body.get("course_id"), max_duration, m.fail_next, lab_def)
    s.mode = 'authoring' if authoring else None
    s.launch_ip = launch_ip
    s.library_lab_id = library
    s.definition = body.get('lab')
    if body.get("checks") is not None:
        problems = checks_problems(m, s.key, body["checks"])
        if problems:
            s.checks_error = {"code": "checks_invalid", "problems": problems}
        else:
            s.checks, s.checks_def = body["checks"], checks_hash(body["checks"])
    m.fail_next = None
    if m.setup_fail_next is not None and normal_setup(body.get("lab")):
        want = m.setup_fail_next
        steps = normal_setup(body.get("lab"))
        step = next((x for x in steps if x["id"] == want.get("step")), steps[0])
        s.fail = {"code": "SETUP_FAILED", "retryable": False}
        # An authoring run stays up for debugging (CONTRACTS 2.8, SETUP_DEBUG_MINUTES); "debug": false — as a student's
        s.setup_debug = authoring and want.get("debug", True) is not False
        s.setup_error = {"step": step["id"], "node": step["node"], "exit_code": int(want.get("exit_code", 100)),
                         "message": str(want.get("message", "E: Unable to locate package nginx"))[:100]}
        output = want.get("output", {"stdout": "Reading package lists...\nBuilding dependency tree...\n",
                                     "stderr": "E: Unable to locate package nginx\n"})
        if isinstance(output, dict) and any(output.get(k) for k in ("stdout", "stderr")):
            s.setup_error["output"] = {k: str(output.get(k) or "")[-4000:] for k in ("stdout", "stderr")}
        m.setup_fail_next = None
    s.workspace = m.workspaces.setdefault((site, user_id, instance_id, s.key), len(m.workspaces) + 1)
    if s.workspace not in m.workspace_vars:  # CONTRACTS 2.6 `vars`: drawn once for the project of the workspace
        m.workspace_vars[s.workspace] = draw_vars(m.labs.get(s.key, {}).get("vars"))
    for node in m.labs[s.key]['doc']['topology']['nodes']:
        m.stopped_nodes.discard(node['node_id'])
    m.sessions.append(s)
    if not authoring:
        m.student_directories.add((site, user_id))
    log.info("session %s: user %s, activity %s, lab %s, %s min, client %s", s.id, user_id, instance_id, s.key,
             max_duration, body.get("client"))
    return web.json_response(m.present(s), status=201)


def checks_hash(doc):
    return "sha256:" + hashlib.sha256(canonical(doc).encode()).hexdigest()


def checks_problems(m, key, doc):
    """Problems of a gns3lab.checks/1 of an activity against a lab, like the manager: here only the shape and the nodes
    of the scripts."""
    if not isinstance(doc, dict) or doc.get("format") != "gns3lab.checks/1":
        return [{"path": "checks.format", "code": "required", "message": "gns3lab.checks/1"}]
    names = {n["name"] for n in m.labs[key]["doc"]["topology"]["nodes"]} if key in m.labs else set()
    return [{"path": f"checks.scripts[{i}].node", "code": "unknown_node", "message": str(sc.get("node"))}
            for i, sc in enumerate(doc.get("scripts") or []) if sc.get("node") not in names]


async def validate_checks(request):
    site_of(request)
    m: Manager = request.app["m"]
    try:
        body = await read_body(request, {"lab": 1, "lab_ref": 1, "checks": 1})
        if ("lab" in body) == ("lab_ref" in body) or "checks" not in body:
            raise KeyError("lab or lab_ref, and checks")
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    except (KeyError, json.JSONDecodeError):
        return error(400, "invalid_request", "Exactly one of lab and lab_ref, and checks")
    if "lab" in body:
        problems, normal = lab_problems(body["lab"])
        if problems:
            return error(422, "lab_invalid", f"{len(problems)} problem(s) in the lab", problems=problems)
        key = lab_hash(normal)
        m.labs.setdefault(key, {"doc": lab_document(normal, key), "statuses": {}, "facts": {}})
    else:
        key = body["lab_ref"]
        if key not in m.labs:
            return error(404, "lab_not_found", "Unknown lab_ref")
    problems = checks_problems(m, key, body["checks"])
    if problems:
        return error(422, "checks_invalid", "The checks do not fit the lab", problems=problems)
    return web.json_response({"checks_def": checks_hash(body["checks"]), "warnings": []})


async def put_checks_definition(request):
    m: Manager = request.app["m"]
    s = own(request, site_of(request))
    try:
        body = await read_body(request, {"checks": 1})
        if "checks" not in body:
            raise KeyError("checks")
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    except (KeyError, json.JSONDecodeError):
        return error(400, "invalid_request", "checks is required")
    if s.status() in ("stopped", "failed"):
        return error(409, "session_not_running", "Session is not running")
    forced, m.checks_definition_next = m.checks_definition_next, None
    doc = body["checks"]
    problems = [{"path": "checks", "code": "unknown_node", "message": "mock"}] if forced == 422 else (
        checks_problems(m, s.key, doc) if doc is not None else [])
    if problems:
        return error(422, "checks_invalid", "The checks do not fit the lab", problems=problems)
    s.checks, s.checks_def, s.checks_error = doc, checks_hash(doc) if doc is not None else None, None
    log.info("session %s: checks of the activity replaced, %s", s.id, s.checks_def or "the lab's own")
    return web.json_response({"checks_def": s.checks_def, "checks_source": "activity" if doc is not None else "lab"})


async def mock_checks_definition_next(request):
    body = await request.json()
    request.app["m"].checks_definition_next = int(body.get("status") or 0) or None
    return web.json_response({"ok": True})


def own(request, site):
    s = next((x for x in request.app["m"].sessions if x.id == request.match_info["sid"] and x.site == site), None)
    if not s:
        raise web.HTTPNotFound(text=json.dumps({"error": "session_not_found", "message": "Unknown session"}),
                               content_type="application/json")
    return s


async def get_session(request):
    return web.json_response(request.app["m"].present(own(request, site_of(request))))


async def stop_session(request):
    s = own(request, site_of(request))
    try:
        body = await read_body(request, {"requested_by_user_id": 1})
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    if s.status() not in ("stopped", "failed") and s.stop_requested is None:
        request.app['m'].observe(s)
        s.stop_requested = time.time()
        by = body.get("requested_by_user_id")
        s.stopped_by_teacher = by is not None and by != s.user_id
    return web.json_response(request.app["m"].present(s))


def purge_sessions(m, matches):
    """Stop the live sessions that match, forget the finished ones; {workspaces, pending} as the manager answers."""
    keys, pending = set(), set()
    for s in list(m.sessions):
        if not matches(s):
            continue
        key = (s.user_id, s.instance_id, s.library_lab_id, s.key)
        keys.add(key)
        if s.status() in ("stopped", "failed"):
            m.sessions.remove(s)
        else:
            pending.add(key)
            if s.stop_requested is None:
                m.observe(s)
                s.stop_requested = time.time()
    return {"workspaces": len(keys), "pending": len(pending)}


async def purge(request):
    site = site_of(request)
    try:
        body = await read_body(request, {"instance_id": 1, "user_id": 1, "library_lab_id": 1})
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    ids = {k: body.get(k) for k in ("instance_id", "user_id", "library_lab_id")}
    if (not any(ids.values()) or (ids["instance_id"] and ids["library_lab_id"])
            or any(v is not None and (not is_int(v) or v <= 0) for v in ids.values())):
        return error(400, "invalid_request", "Name instance_id, user_id or library_lab_id")
    return web.json_response(purge_sessions(request.app["m"], lambda s: s.site == site and all(
        v is None or getattr(s, k) == v for k, v in ids.items())))


async def reconcile(request):
    site = site_of(request)
    try:
        body = await read_body(request, {"instance_ids": 1})
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    ids = body.get("instance_ids")
    if not isinstance(ids, list) or not ids or not all(is_int(i) and i > 0 for i in ids):
        return error(400, "invalid_request", "instance_ids: a non-empty list of positive integers")
    return web.json_response(purge_sessions(request.app["m"], lambda s: s.site == site and s.instance_id is not None
                                            and s.instance_id <= max(ids) and s.instance_id not in ids))


async def image_capture(request):
    site = site_of(request)
    session = own(request, site)
    if request.method == 'GET':
        return web.json_response(session.capture) if session.capture else error(404, 'capture_not_found', 'No capture')
    if session.mode != 'authoring':
        return error(409, 'not_authoring', 'Authoring session required')
    if session.capture and session.capture['state'] in ('running', 'done'):
        code = 'capture_in_progress' if session.capture['state'] == 'running' else 'capture_done'
        return error(409, code, code)
    if session.status() not in ('running', 'stopped'):
        return error(409, 'session_not_running', 'Session must run or be stopped')
    body = await request.json()
    force = body.get('force', False)
    if type(force) is not bool:
        return error(400, 'invalid_request', 'force must be boolean')
    manager = request.app['m']
    manager.observe(session)
    selected = body.get('nodes')
    names = {n['name']: n for n in (session.definition or {}).get('nodes', [])}
    if (not isinstance(selected, list) or not 1 <= len(selected) <= 10 or
            len({n.get('name') for n in selected}) != len(selected)):
        return error(400, 'invalid_request', 'Invalid node selection')
    for n in selected:
        image = next((i for i in IMAGES if i['id'] == names.get(n.get('name'), {}).get('image')), None)
        if not image or image['kind'] != 'qemu' or image.get('capture') is False:
            return error(422, 'lab_invalid', 'Node cannot be captured')
        if n['name'] not in manager.started_nodes.get(session.workspace, set()):
            return error(422, 'lab_invalid', 'Node never started', problems=[{'code': 'never_started'}])
    unsafe = [n['name'] for n in selected if session.node_statuses.get(n['name']) != 'stopped'] if session.status() == 'stopped' else []
    if unsafe and not force:
        return error(409, 'guest_not_stopped', 'Start the lab again or save as is',
                     nodes=[{'name': name, 'reason': 'SESSION_STOPPED'} for name in unsafe])
    session.capture = {'schema': 'gns3lab.capture/1', 'state': 'running', 'stage': 'quiesce', 'error': None}

    async def finish():
        forced = list(unsafe)
        if session.status() == 'running':
            await asyncio.sleep(0.15)
            errors = []
            ids = {n['name']: n['node_id'] for n in manager.labs[session.key]['doc']['topology']['nodes']}
            manager.observe(session)
            for item in selected:
                name = item['name']
                if session.node_statuses.get(name) == 'stopped':
                    continue
                reason = manager.shutdown_errors.get(name) if manager.shutdown_supported else 'GUEST_SHUTDOWN_UNSUPPORTED'
                if reason:
                    errors.append({'name': name, 'reason': reason})
                else:
                    manager.stopped_nodes.add(ids[name])
                    for ws in list(request.app['consoles'].get(ids[name], ())):
                        await ws.close()
            manager.observe(session)
            if errors and not force:
                session.capture = {'schema': 'gns3lab.capture/1', 'state': 'failed', 'stage': 'quiesce',
                                   'error': {'code': 'GUEST_NOT_STOPPED', 'retryable': True, 'nodes': errors}}
                return
            forced = [item['name'] for item in errors]
        session.capture['stage'] = 'stopping'
        session.stop_requested = time.time()
        await asyncio.sleep(float(os.environ.get('MOCK_CAPTURE_DELAY', '3')) + STOPPING_FOR)
        if request.app['m'].capture_fail:
            session.capture = {'schema': 'gns3lab.capture/1', 'state': 'failed',
                               'error': {'code': 'CAPTURE_NODE_MISSING', 'retryable': False, 'node': selected[-1]['name']}}
            return
        staged, result = [], {}
        for n in selected:
            parent = next(i for i in IMAGES if i['id'] == names[n['name']]['image'])
            base_id = parent.get('derived', {}).get('base', parent['id'])
            base = next(i for i in IMAGES if i['id'] == base_id)
            identity = 'd-' + secrets.token_hex(6)
            image = dict(base, id=identity, title=n['title'], featured=False, retired=False,
                         derived={'base': base_id, 'base_sha256': 'sha256:' + 'a' * 64,
                                  'sha256': 'sha256:' + secrets.token_hex(32), 'size': 1048576,
                                  'author_user_id': session.user_id, 'published_at': iso(time.time()), 'forced': n['name'] in forced,
                                  'description': n.get('description', ''),
                                  'source': {'library_lab_id': session.library_lab_id, 'node': n['name']},
                                  'supersedes': parent['id'] if parent.get('derived', {}).get('author_user_id') == session.user_id and parent['derived']['source'] == {'library_lab_id': session.library_lab_id, 'node': n['name']} else None})
            previous = [i for i in IMAGES if i.get('derived', {}).get('author_user_id') == session.user_id and i['derived']['source'] == {'library_lab_id': session.library_lab_id, 'node': n['name']}]
            image['derived']['supersedes'] = previous[-1]['id'] if previous else None
            staged.append(image)
            result[n['name']] = identity
        IMAGES.extend(staged)
        session.capture = {'schema': 'gns3lab.capture/1', 'state': 'done', 'images': result, 'forced': forced, 'error': None}
    task = asyncio.create_task(finish())
    request.app['capture_tasks'].add(task)
    task.add_done_callback(request.app['capture_tasks'].discard)
    return web.json_response(session.capture, status=202)


async def mock_capture_failure(request):
    request.app['m'].capture_fail = request.match_info['mode'] == 'on'
    return web.json_response({'fail': request.app['m'].capture_fail})


async def mock_shutdown_failure(request):
    body = await request.json()
    request.app['m'].shutdown_errors = body.get('nodes', {})
    request.app['m'].shutdown_supported = body.get('supported', True)
    return web.json_response({'nodes': request.app['m'].shutdown_errors})


async def image_patch(request):
    site_of(request)
    image = next((i for i in IMAGES if i['id'] == request.match_info['image']), None)
    if image is None:
        return error(404, 'not_found', 'Unknown image')
    if not image.get('derived'):
        return error(409, 'image_static', 'Static image')
    body = await read_body(request, {'title': 1, 'description': 1, 'featured': 1, 'retired': 1})
    if not body:
        return error(400, 'invalid_request', 'Empty image patch')
    for key, value in body.items():
        if key == 'description':
            image['derived'][key] = value
        else:
            image[key] = value
    return web.json_response(image)


async def console_ticket(request):
    s = own(request, site_of(request))
    m: Manager = request.app["m"]
    try:
        body = await read_body(request, {"node_id": 1, "readonly": 1, "issued_for_user_id": 1})
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    mt = m.maintenance_state()
    if mt and mt["state"] != "announced":
        return error(503, "maintenance", "Лабы останавливаются: техническое обслуживание", maintenance=mt)
    if s.status() != "running":
        return error(409, "session_not_running", "Session is not running")
    node_id = body.get("node_id")
    if node_id not in {n["node_id"] for n in m.labs[s.key]["doc"]["topology"]["nodes"]}:
        return error(404, "node_not_found", "Node does not belong to this session")
    if not m.stale and node_id in m.stopped_nodes:
        return error(409, "node_not_running", "Node is not running")
    readonly = bool(body.get("readonly"))
    screen = m.node_console(node_id) == "vnc"
    grant = {"slot": SLOT_ADDRESS, "project_id": s.project_id, "nodes": [node_id], "readonly": readonly,
             "who": f"{s.id}:{'observer' if readonly else 'owner'}"}
    if screen:
        grant["console"] = "vnc"  # CONTRACTS §6: only for vnc, the tickets of text consoles stay as they were
    try:
        async with request.app["http"].post(f"{GW_INTERNAL_URL}/internal/tickets", json=grant,
                                            headers={"X-Internal-Key": GW_INTERNAL_KEY}) as resp:
            if resp.status != 200:
                return error(502, "gateway_unavailable", f"Gateway answered {resp.status}")
            ticket = await resp.json()
    except Exception as exc:  # noqa: BLE001 - any transport problem is "gateway unavailable"
        return error(502, "gateway_unavailable", f"Gateway: {type(exc).__name__}")
    return web.json_response({"ticket": ticket["ticket"], "gateway_url": GW_PUBLIC_URL,
                              "expires_in": ticket.get("expires_in", 30)})


async def activity_ticket(request):
    """POST /sessions/{id}/activity-tickets: the owner's consoles for an observer (CONTRACTS §6.3), from the real gateway."""
    s = own(request, site_of(request))
    try:
        await read_body(request, {"issued_for_user_id": 1})
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    if s.status() != "running":
        return error(409, "session_not_running", "Session is not running")
    grant = {"slot": SLOT_ADDRESS, "project_id": s.project_id, "activity": True, "who": f"{s.id}:observer"}
    try:
        async with request.app["http"].post(f"{GW_INTERNAL_URL}/internal/tickets", json=grant,
                                            headers={"X-Internal-Key": GW_INTERNAL_KEY}) as resp:
            if resp.status != 200:
                return error(502, "gateway_unavailable", f"Gateway answered {resp.status}")
            ticket = await resp.json()
    except Exception as exc:  # noqa: BLE001 - any transport problem is "gateway unavailable"
        return error(502, "gateway_unavailable", f"Gateway: {type(exc).__name__}")
    return web.json_response({"ticket": ticket["ticket"], "gateway_url": GW_PUBLIC_URL,
                              "expires_in": ticket.get("expires_in", 30)})


async def session_facts(request):
    s = own(request, site_of(request))
    doc = request.app["m"].facts(s)
    since = request.query.get("since_rev")
    if since is not None and since.isdigit() and int(since) == doc["rev"]:
        return web.Response(status=304)
    return web.json_response(doc)


async def refresh_facts(request):
    s = own(request, site_of(request))
    if s.status() != "running":
        return error(409, "session_not_running", "Session is not running")
    now = time.time()
    # More often than every 10 s a refresh does not start a new collection, the answer is 202 all the same.
    if s.facts_refreshed is None or now - s.facts_refreshed >= FACTS_REFRESH_EVERY:
        s.facts_refreshed = now
        s.facts_rev += 1
        s.facts_variant = "broken" if s.facts_variant == "ok" else "ok"
        log.info("session %s: facts refreshed, rev %s, %s", s.id, s.facts_rev, s.facts_variant)
    return web.Response(status=202)


async def mock_facts_node(request):
    m: Manager = request.app["m"]
    node_id, action = request.match_info["node"], request.match_info["action"]
    body = await request.json() if (await request.text()).strip() else {}
    if action == "fail":
        m.fact_errors[node_id] = (str(body.get("code", "unreachable")), time.time())
    else:
        m.fact_errors.pop(node_id, None)
    m.fact_changes += 1
    return web.json_response({"node_id": node_id, "error": m.fact_errors.get(node_id, (None,))[0]})


async def mock_facts_stall(request):
    m: Manager = request.app["m"]
    m.facts_stalled = time.time() if request.match_info["mode"] == "on" else None
    return web.json_response({"stalled": m.facts_stalled is not None})


async def mock_node(request):
    m: Manager = request.app["m"]
    node_id, action = request.match_info["node"], request.match_info["action"]
    if action == "stop":
        m.stopped_nodes.add(node_id)
        for ws in list(request.app["consoles"].get(node_id, ())):
            await ws.close()  # консоль на стороне слота закрылась
    else:
        m.stopped_nodes.discard(node_id)
    return web.json_response({"node_id": node_id, "status": "stopped" if action == "stop" else "started"})


async def mock_fail_next(request):
    body = await request.json() if (await request.text()).strip() else {}
    m: Manager = request.app["m"]
    m.fail_next = {"code": str(body.get("code", "SLOT_START_FAILED")), "retryable": bool(body.get("retryable", True))}
    return web.json_response({"fail_next": m.fail_next})


def normal_setup(lab):
    """The run steps of a lab definition (only they can fail with SETUP_FAILED, CONTRACTS §2.5)."""
    steps = lab.get("setup") if isinstance(lab, dict) else None
    return [x for x in steps if isinstance(x, dict) and "run" in x] if isinstance(steps, list) else []


async def mock_setup_fail_next(request):
    body = await request.json() if (await request.text()).strip() else {}
    m: Manager = request.app["m"]
    m.setup_fail_next = {k: body[k] for k in ("step", "exit_code", "message", "output", "debug") if k in body}
    return web.json_response({"setup_fail_next": m.setup_fail_next})


async def mock_stale(request):
    request.app["m"].stale = request.match_info["mode"] == "on"
    return web.json_response({"nodes_stale": request.app["m"].stale})


# ---------------------------------------------------------------- автопроверки (CONTRACTS §2.9)
CHECK_QUEUED_FOR, CHECK_RUNNING_FOR = 1.0, 3.0  # seconds
CHECK_CLASSES = ("critical", "major", "minor", "note")
CHECK_RULES = {  # code -> (group, classes by profile lenient/standard/strict); a part of RULES of lab_manager/checks.py
    "node_stopped": ("l1", ("major", "critical", "critical")), "port_shutdown": ("l1", ("major", "major", "critical")),
    "link_down": ("l1", ("minor", "major", "major")), "segment_split": ("l2", ("major", "critical", "critical")),
    "vlan_wrong": ("l2", ("minor", "major", "major")), "vlan_extra": ("l2", ("note", "minor", "minor")),
    "address_missing": ("addressing", ("major", "major", "critical")),
    "address_extra": ("addressing", ("minor", "major", "major")),
    "gateway_wrong": ("gateways", ("major", "critical", "critical")),
    "unreachable": ("routing", ("major", "critical", "critical")),
    "hostname_wrong": ("host", ("note", "minor", "major")), "trunk_not_pruned": ("l2", ("note", "minor", "major")),
}
CHECK_ALL_CODES = set(CHECK_RULES) | {  # every code of the catalog takes an override
    "config_not_saved", "link_suspended", "unused_port_up", "segments_merged", "member_isolated", "vlan_mismatch",
    "tag_not_allowed", "vlan_name_wrong", "vlan_extra_used", "mgmt_vlan_missing", "address_wrong", "mask_wrong",
    "address_misplaced", "address_apipa", "address_not_private", "address_duplicate", "subnet_overlap", "subnet_mixed",
    "address_not_saved", "config_not_applied", "gateway_missing", "forwarding_off", "forwarding_on_host",
    "nat_missing", "script_failed"}
CHECK_DEFAULT_THRESHOLDS = [{"mark": 5, "critical": 0, "major": 0, "minor": 1},
                            {"mark": 4, "critical": 0, "major": 1, "minor": 3},
                            {"mark": 3, "critical": 0, "major": 3, "minor": None}]


def normalize_grading(raw):
    """Like checks.normalize_grading of the manager: defaults for what is missing, ValueError for what is wrong."""
    raw = raw or {}
    profile = raw.get("profile", "standard")
    if profile not in ("lenient", "standard", "strict"):
        raise ValueError("grading.profile")
    overrides = raw.get("overrides", {}) or {}
    if not isinstance(overrides, dict):
        raise ValueError("grading.overrides")
    for code, cls in overrides.items():
        if code not in CHECK_ALL_CODES or cls not in CHECK_CLASSES:
            raise ValueError(f"grading.overrides.{code}")
    thresholds = raw.get("thresholds", CHECK_DEFAULT_THRESHOLDS)
    if not isinstance(thresholds, list) or not 1 <= len(thresholds) <= 10:
        raise ValueError("grading.thresholds")
    previous = None
    for row in thresholds:
        if not isinstance(row, dict) or set(row) - {"mark", "critical", "major", "minor"}:
            raise ValueError("grading.thresholds")
        if not is_int(row.get("mark")) or not 0 <= row["mark"] <= 100 or (previous is not None and row["mark"] >= previous):
            raise ValueError("grading.thresholds.mark")
        for cls in ("critical", "major", "minor"):
            if row.get(cls) is not None and (not is_int(row[cls]) or row[cls] < 0):
                raise ValueError(f"grading.thresholds.{cls}")
        previous = row["mark"]
    fail = raw.get("fail_mark", 2)
    if not is_int(fail) or not 0 <= fail < previous:
        raise ValueError("grading.fail_mark")
    return {"profile": profile, "overrides": overrides,
            "thresholds": [{k: row.get(k) for k in ("mark", "critical", "major", "minor")} for row in thresholds],
            "fail_mark": fail}


def check_findings(m, s, grading):
    """Plausible findings for the facts the session shows now: right config or the broken one."""
    names = [n["name"] for n in m.labs[s.key]["doc"]["topology"]["nodes"]] or ["PC1"]
    a, b = names[0], names[1 % len(names)]
    if s.facts_variant == "broken":
        raw = [
            ("f1", "vlan_wrong", None, [b], [{"node": b, "iface": "Ethernet0/1"}],
             f"{b}: порт Ethernet0/1 в VLAN 1, а должен быть в VLAN 10 (сегмент LAN1)"),
            ("f2", "segment_split", "f1", [a, b], [],
             f"Сегмент LAN1: {a} и {b} в разных L2-доменах"),
            ("f3", "unreachable", "f1", [a], [], f"{a}: нет пути до сегмента LAN2"),
            ("f4", "address_missing", None, [a], [{"node": a, "iface": "eth0"}],
             f"{a}: на eth0 нет адреса 192.168.10.2/24 (кабель к {b})"),
            ("f5", "hostname_wrong", None, [a], [], f"{a}: hostname «localhost», а должен быть «{a}»"),
        ]
    else:
        raw = [
            ("f1", "vlan_extra", None, [b], [], f"{b}: создан VLAN 99, которого нет в задании"),
            ("f2", "address_extra", None, [a], [{"node": a, "iface": "eth1"}],
             f"{a}: лишний адрес 10.0.0.5/24 на неподключённом интерфейсе eth1"),
        ]
    level = ("lenient", "standard", "strict").index(grading["profile"])
    findings = []
    for fid, code, cause, nodes, ifaces, message in raw:
        group, classes = CHECK_RULES[code]
        base = classes[level]
        cls = grading["overrides"].get(code, base)
        findings.append({"id": fid, "code": code, "group": group, "class": cls, "base_class": base,
                         "counted": cause is None and cls != "note", "caused_by": cause, "nodes": nodes,
                         "ifaces": ifaces, "message": message})
    return findings


def check_scripts(nodes):
    """Teacher's scripts of a run (CONTRACTS §2.9 `result.scripts`): one passed and passes a value on, one failed, one
    waited for the failed one (`needs`), as the demo of the report."""
    a, b = nodes[0], nodes[1 % len(nodes)]
    return [
        {"id": "web", "node": a, "status": "pass", "exit_code": 0, "stdout": "active\n200", "stderr": "",
         "truncated": False, "duration_ms": 412, "captures": {"state": "active"}},
        {"id": "ping", "node": b, "status": "fail", "reason": "exit", "exit_code": 1, "stdout": "",
         "stderr": "connect: Network is unreachable", "truncated": False, "duration_ms": 37},
        {"id": "site", "node": b, "status": "skipped", "reason": "needs_failed", "blocked_by": "ping", "exit_code": None,
         "stdout": "", "stderr": "", "truncated": False, "duration_ms": None},
    ]


def check_result(m, s, run):
    if run["_outcome"] == "incomplete":
        return {"outcome": "incomplete", "mark": None, "counts": dict.fromkeys(CHECK_CLASSES, 0),
                "rules": [{"code": "vlan_wrong", "group": "l2", "status": "skipped", "reason": "stale_facts"}], "findings": []}
    findings = check_findings(m, s, run["grading"])
    scripts = []
    if run.get("_scripts"):
        names = [n["name"] for n in m.labs[s.key]["doc"]["topology"]["nodes"]] or ["PC1"]
        scripts = check_scripts(names)
        failed = scripts[1]
        cls = run["grading"]["overrides"].get("script_failed", "minor")
        findings.append({"id": f"f{len(findings) + 1}", "code": "script_failed", "script_id": "ping", "group": "routing",
                         "class": cls, "base_class": "minor", "counted": cls != "note", "caused_by": None,
                         "nodes": [failed["node"]], "ifaces": [],
                         "message": f"{failed['node']} видит сервер: код выхода 1, ожидался 0"})
    counts = dict.fromkeys(CHECK_CLASSES, 0)
    for f in findings:
        if f["caused_by"] is None:
            counts[f["class"]] += 1
    mark = run["grading"]["fail_mark"]
    for row in run["grading"]["thresholds"]:
        if all(row[c] is None or counts[c] <= row[c] for c in ("critical", "major", "minor")):
            mark = row["mark"]
            break
    failed = {f["code"] for f in findings}
    failed.discard("script_failed")
    rules = [{"code": code, "group": group, "status": "fail" if code in failed else "pass"}
             for code, (group, _) in CHECK_RULES.items()]
    rules.append({"code": "address_not_saved", "group": "addressing", "status": "skipped", "reason": "no_collector"})
    if scripts:
        rules.append({"code": "script_failed", "group": "host", "status": "fail"})
    return {"outcome": "graded", "mark": mark, "counts": counts, "rules": rules, "findings": findings,
            "scripts": scripts, "nonce": secrets.token_hex(8) if scripts else None}


def present_run(m, s, run, full=True):
    now = time.time()
    age = now - run["_created"]
    if s.status() != "running" and age < CHECK_QUEUED_FOR + CHECK_RUNNING_FOR and run["_final"] is None:
        run["_final"] = ("failed", {"code": "CHECK_FAILED", "message": "Сессия остановлена во время проверки"}, None)
    if run["_final"] is None and age >= CHECK_QUEUED_FOR + CHECK_RUNNING_FOR:
        if run["_outcome"] == "failed":
            run["_final"] = ("failed", {"code": "SLOT_UNAVAILABLE", "message": "Слот не ответил"}, None)
        else:
            run["_final"] = ("done", None, check_result(m, s, run))
    if run["_final"] is not None:
        status, err, result = run["_final"]
    else:
        status, err, result = ("queued" if age < CHECK_QUEUED_FOR else "running"), None, None
    finished = run["_created"] + CHECK_QUEUED_FOR + CHECK_RUNNING_FOR if run["_final"] is not None else None
    if result is not None and not full:
        result = {k: v for k, v in result.items() if k not in ("findings", "rules", "scripts")}
    return {"schema": "gns3lab.check-run/1", "run_id": run["run_id"], "session_id": s.id, "status": status,
            "requested_by_user_id": run["requested_by_user_id"], "requested_at": iso(run["_created"]),
            "started_at": iso(run["_created"] + CHECK_QUEUED_FOR) if age >= CHECK_QUEUED_FOR else None,
            "finished_at": iso(finished) if finished else None, "facts_rev": s.facts_rev,
            "checks_def": s.checks_def, "grading": run["grading"], "result": result, "error": err}


def iso_body(op_id, op):
    body = {"schema": "gns3lab.iso/1", "operation_id": op_id}
    if op["polls"] > 0:
        return {**body, "status": "running", "stage": "iso_build", "progress": 50}
    if op["error"]:
        return {**body, "status": "failed", "error": {"code": op["error"], "message": "mock"}}
    return {**body, "status": "succeeded", "result": {"files": 3, "bytes": 391168, "targets": [
        {"node_id": t, "status": "attached"} for t in op["targets"]]}}


async def start_iso(request):
    m: Manager = request.app["m"]
    s = own(request, site_of(request))
    try:
        body = await read_body(request, {"node_id": 1, "requested_by_user_id": 1})
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    except json.JSONDecodeError:
        return error(400, "invalid_request", "Body is not JSON")
    if s.status() != "running":
        return error(409, "session_not_running", "Session is not running")
    roles = m.present(s).get("iso")
    if not roles or body.get("node_id") not in roles["sources"]:
        return error(409, "iso_not_available", "The image of this node gives no ISO")
    if any(op["sid"] == s.id and op["polls"] > 0 for op in m.iso_ops.values()):
        return error(409, "iso_in_progress", "Другая операция слота ещё идёт, повторите позже")
    op_id = str(uuid.uuid4())
    m.iso_ops[op_id] = {"sid": s.id, "source": body["node_id"], "polls": 2, "error": m.iso_next_error,
                        "targets": [t for t in roles["targets"] if t != body["node_id"]]}
    m.iso_next_error = None
    log.info("session %s: ISO of %s", s.id, body["node_id"])
    return web.json_response(iso_body(op_id, m.iso_ops[op_id]), status=202)


async def get_iso(request):
    m: Manager = request.app["m"]
    s = own(request, site_of(request))
    op_id = request.match_info["op"]
    op = m.iso_ops.get(op_id)
    if op is None or op["sid"] != s.id:
        return error(404, "iso_not_found", "Unknown ISO operation")
    op["polls"] = max(0, op["polls"] - 1)
    return web.json_response(iso_body(op_id, op))


async def mock_iso_next(request):
    m: Manager = request.app["m"]
    m.iso_next_error = (await request.json()).get("error")
    return web.json_response({"error": m.iso_next_error})


async def start_check(request):
    m: Manager = request.app["m"]
    s = own(request, site_of(request))
    try:
        body = await read_body(request, {"requested_by_user_id": 1,
                                         "grading": {"profile": 1, "overrides": 1, "thresholds": 1, "fail_mark": 1}})
        by = body["requested_by_user_id"]
        if not is_int(by) or by <= 0:
            raise ValueError("requested_by_user_id")
        grading = normalize_grading(body.get("grading"))
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return error(400, "invalid_request", f"Invalid fields: {exc}")
    if s.status() != "running":
        return error(409, "session_not_running", "Session is not running")
    if s.checks_error:
        return error(409, "checks_invalid", "The checks of the activity do not fit the lab", problems=s.checks_error["problems"])
    active = next((r for r in s.check_runs if present_run(m, s, r)["status"] in ("queued", "running")), None)
    if active:
        return error(409, "check_in_progress", "Проверка уже идёт", run_id=active["run_id"])
    run = {"run_id": "c-" + secrets.token_hex(8), "requested_by_user_id": by, "grading": grading,
           "_created": time.time(), "_outcome": m.check_next or "graded", "_final": None, "_scripts": m.check_scripts}
    m.check_next = None
    s.check_runs.append(run)
    log.info("session %s: check %s by %s, %s", s.id, run["run_id"], by, run["_outcome"])
    return web.json_response(present_run(m, s, run), status=202)


async def list_checks(request):
    m: Manager = request.app["m"]
    s = own(request, site_of(request))
    return web.json_response({"runs": [present_run(m, s, r, full=False) for r in reversed(s.check_runs)]})


async def get_check(request):
    m: Manager = request.app["m"]
    s = own(request, site_of(request))
    run = next((r for r in s.check_runs if r["run_id"] == request.match_info["run"]), None)
    return web.json_response(present_run(m, s, run)) if run else error(404, "check_not_found", "Unknown check run")


async def forecasts(request):
    m: Manager = request.app["m"]
    site = site_of(request)
    try:
        body = await read_body(request, {"session_ids": 1, "details": 1,
                                         "grading": {"profile": 1, "overrides": 1, "thresholds": 1, "fail_mark": 1}})
        ids = body["session_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 200 or not all(isinstance(i, str) for i in ids):
            raise ValueError("session_ids")
        grading = normalize_grading(body.get("grading"))
    except Unsupported as exc:
        return error(400, "unsupported_field", f"Unsupported field: {exc}")
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return error(400, "invalid_request", f"Invalid fields: {exc}")
    out = []
    for sid in dict.fromkeys(ids):
        s = next((x for x in m.sessions if x.id == sid and x.site == site), None)
        if s is None:
            out.append({"session_id": sid, "found": False, "forecast": None})
            continue
        if s.status() not in ("running", "stopping", "stopped"):
            out.append({"session_id": sid, "found": True, "forecast": None})
            continue
        result = check_result(m, s, {"_outcome": "graded", "grading": grading})
        forecast = {"schema": "gns3lab.forecast/1", "facts_rev": s.facts_rev, "assessed_at": iso(time.time()),
                    "outcome": "graded", "mark": result["mark"], "counts": result["counts"],
                    "scripts_ignored": m.check_scripts, "checks_def": s.checks_def}
        if body.get("details") is True:
            forecast["findings"] = result["findings"]
        out.append({"session_id": sid, "found": True, "forecast": forecast})
    return web.json_response({"grading": grading, "forecasts": out})


async def mock_check_next(request):
    body = await request.json() if (await request.text()).strip() else {}
    m: Manager = request.app["m"]
    outcome = body.get("outcome")
    m.check_next = outcome if outcome in ("incomplete", "failed") else None
    if "scripts" in body:
        m.check_scripts = body["scripts"] is True
    return web.json_response({"check_next": m.check_next, "scripts": m.check_scripts})


# ---------------------------------------------------------------- поддельный экран VNC (RFB 3.8)
class ProtocolError(Exception):
    pass


class FakeRfb:
    """A minimal RFB 3.8 server for the graphical console: security None, a small screen, raw rectangles.

    feed() takes the bytes that came from the browser and returns the frames to send back. The picture is made to be
    recognised on a screenshot, and input shows on it: a key press adds a coloured square along the bottom, the pointer
    is a yellow cross, a click leaves a red square, ClientCutText a cyan one. Everything that arrived is also kept in
    `events` (GET /mock/vnc/<node_id>).

    A client that lists the ExtendedDesktopSize pseudo-encoding (-308) is told the size of the screen with it, and
    SetDesktopSize then resizes the screen the way QEMU 8.2 with virtio-gpu and a guest that follows it do: the answer
    to the request is "forwarded" (status 4, the old size), then the guest changes its mode and the server announces
    the new size on its own (reason 0) with the whole picture, the logo drawn again for the new size.
    """
    W, H = 320, 200
    EXT_DESKTOP_SIZE = -308
    MAX_SIZE = 4096
    # noVNC asks for 32 bits per pixel, little endian, red shift 0, green 8, blue 16: the bytes of a pixel are R, G, B, 0.
    FONT = {  # 5x7 letters of the logo
        "V": ["X...X", "X...X", "X...X", "X...X", "X...X", ".X.X.", "..X.."],
        "N": ["X...X", "XX..X", "X.X.X", "X..XX", "X...X", "X...X", "X...X"],
        "C": [".XXX.", "X...X", "X....", "X....", "X....", "X...X", ".XXX."],
    }
    BARS = [(235, 235, 235), (235, 235, 16), (16, 235, 235), (16, 235, 16), (235, 16, 235), (235, 16, 16), (16, 16, 235),
            (16, 16, 16)]

    def __init__(self, name):
        self.name = name
        self.stage = "version"
        self.inbuf = bytearray()
        self.base = bytearray(self.W * self.H * 4)
        self.want = False  # an incremental request waits for a change
        self.dirty = None  # [x0, y0, x1, y1] of what changed since the last update
        self.cross = None
        self.keys = 0
        self.counts = {"key": 0, "pointer": 0, "click": 0, "cut": 0, "resize": 0}
        self.events = []
        self.mask = 0
        self.ext = False  # the client knows ExtendedDesktopSize
        self.draw_logo()
        self.fb = bytearray(self.base)

    def set_size(self, w, h):
        """A new screen size: the picture starts again from the logo, the marks of input are gone."""
        self.W, self.H = w, h
        self.base = bytearray(w * h * 4)
        self.draw_logo()
        self.fb = bytearray(self.base)
        self.cross, self.dirty = None, None

    # -------- drawing
    def fill(self, buf, x, y, w, h, rgb):
        x0, y0, x1, y1 = max(0, x), max(0, y), min(self.W, x + w), min(self.H, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        row = bytes((rgb[0], rgb[1], rgb[2], 0)) * (x1 - x0)
        for yy in range(y0, y1):
            buf[(yy * self.W + x0) * 4:(yy * self.W + x1) * 4] = row

    def draw_logo(self):
        for yy in range(self.H):  # a dark blue gradient, the same for any height
            g = yy * 200 // self.H
            self.fill(self.base, 0, yy, self.W, 1, (10, 24 + g // 8, 48 + g // 4))
        bar = self.W // len(self.BARS)
        for i, rgb in enumerate(self.BARS):
            self.fill(self.base, i * bar, 0, bar, 60, rgb)
        scale, gap, top = 8, 8, 76
        left = (self.W - (3 * 5 * scale + 2 * gap)) // 2
        for n, letter in enumerate("VNC"):
            for row, line in enumerate(self.FONT[letter]):
                for col, ch in enumerate(line):
                    if ch == "X":
                        self.fill(self.base, left + n * (5 * scale + gap) + col * scale, top + row * scale, scale, scale,
                                  (250, 250, 250))
        self.fill(self.base, 0, 0, self.W, 2, (255, 140, 0))  # the frame
        self.fill(self.base, 0, self.H - 2, self.W, 2, (255, 140, 0))
        self.fill(self.base, 0, 0, 2, self.H, (255, 140, 0))
        self.fill(self.base, self.W - 2, 0, 2, self.H, (255, 140, 0))

    def touch(self, x0, y0, x1, y1):
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(self.W, x1), min(self.H, y1)
        d = self.dirty
        self.dirty = [x0, y0, x1, y1] if d is None else [min(d[0], x0), min(d[1], y0), max(d[2], x1), max(d[3], y1)]

    def mark(self, x, y, size, rgb):
        """A square that stays on the picture."""
        self.fill(self.base, x, y, size, size, rgb)
        self.fill(self.fb, x, y, size, size, rgb)
        self.touch(x, y, x + size, y + size)

    def move_cross(self, x, y):
        if self.cross:  # put back what the old cross covered
            ox, oy = self.cross
            for yy in range(max(0, oy - 7), min(self.H, oy + 8)):
                a, b = (yy * self.W + max(0, ox - 7)) * 4, (yy * self.W + min(self.W, ox + 8)) * 4
                self.fb[a:b] = self.base[a:b]
            self.touch(ox - 7, oy - 7, ox + 8, oy + 8)
        self.cross = (x, y)
        self.fill(self.fb, x - 6, y - 1, 13, 3, (255, 230, 0))
        self.fill(self.fb, x - 1, y - 6, 3, 13, (255, 230, 0))
        self.touch(x - 7, y - 7, x + 8, y + 8)

    # -------- protocol
    def record(self, kind, **fields):
        self.counts[kind] += 1
        self.events.append({"type": kind, **fields})
        del self.events[:-200]

    def desktop_size(self, reason, status):
        """A FramebufferUpdate with one ExtendedDesktopSize rectangle (x: why, y: status) and the whole new picture."""
        screen = struct.pack(">IHHHHI", 0, 0, 0, self.W, self.H, 0)
        rects = [struct.pack(">HHHHi", reason, status, self.W, self.H, self.EXT_DESKTOP_SIZE) + struct.pack(">B3x", 1)
                 + screen]
        if reason == 0:
            rects.append(struct.pack(">HHHHi", 0, 0, self.W, self.H, 0) + bytes(self.fb))
        self.dirty, self.want = None, False
        return struct.pack(">BxH", 0, len(rects)) + b"".join(rects)

    def update(self, x, y, w, h):
        x, y = max(0, min(x, self.W)), max(0, min(y, self.H))
        w, h = min(w, self.W - x), min(h, self.H - y)
        head = struct.pack(">BxH", 0, 1) + struct.pack(">HHHHi", x, y, w, h, 0)
        rows = b"".join(bytes(self.fb[(yy * self.W + x) * 4:(yy * self.W + x + w) * 4]) for yy in range(y, y + h))
        self.dirty, self.want = None, False
        return head + rows

    def feed(self, data):
        self.inbuf += data
        out = []
        while True:
            buf = self.inbuf
            if self.stage == "version":
                if len(buf) < 12:
                    break
                if bytes(buf[:12]) != b"RFB 003.008\n":
                    raise ProtocolError(f"unexpected protocol version {bytes(buf[:12])!r}")
                del buf[:12]
                out.append(bytes([1, 1]))  # one security type: None
                self.stage = "security"
            elif self.stage == "security":
                if len(buf) < 1:
                    break
                if buf[0] != 1:
                    raise ProtocolError(f"security type {buf[0]} chosen")
                del buf[:1]
                out.append(struct.pack(">I", 0))  # SecurityResult: ok
                self.stage = "init"
            elif self.stage == "init":
                if len(buf) < 1:
                    break
                del buf[:1]  # the shared flag
                name = f"Mock {self.name}".encode()
                pixel_format = struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 0, 8, 16)
                out.append(struct.pack(">HH", self.W, self.H) + pixel_format + struct.pack(">I", len(name)) + name)
                self.stage = "ready"
            else:
                if not buf:
                    break
                size = {0: 20, 3: 10, 4: 8, 5: 6}.get(buf[0])
                if buf[0] == 2 and len(buf) >= 4:
                    size = 4 + 4 * struct.unpack(">H", bytes(buf[2:4]))[0]
                elif buf[0] == 6 and len(buf) >= 8:
                    size = 8 + struct.unpack(">I", bytes(buf[4:8]))[0]
                elif buf[0] == 251 and len(buf) >= 8:
                    size = 8 + 16 * buf[6]
                elif buf[0] not in (2, 6, 251) and size is None:
                    raise ProtocolError(f"client message {buf[0]} is not supported")
                if size is None or len(buf) < size:
                    break
                msg = bytes(buf[:size])
                del buf[:size]
                out.extend(self.message(msg))
        return out

    def message(self, msg):
        kind = msg[0]
        if kind == 2:  # SetEncodings
            count = struct.unpack(">H", msg[2:4])[0]
            encodings = struct.unpack(f">{count}i", msg[4:4 + 4 * count])
            self.ext = self.EXT_DESKTOP_SIZE in encodings
        elif kind == 251:  # SetDesktopSize
            w, h = struct.unpack(">HH", msg[2:6])
            self.record("resize", w=w, h=h)
            log.info("vnc %s: resize to %dx%d", self.name, w, h)
            if not self.ext:
                return []
            if not (1 <= w <= self.MAX_SIZE and 1 <= h <= self.MAX_SIZE):
                return [self.desktop_size(1, 3)]  # invalid screen layout
            forwarded = self.desktop_size(1, 4)
            self.set_size(w, h)
            return [forwarded, self.desktop_size(0, 0)]
        elif kind == 3:  # FramebufferUpdateRequest
            incremental, x, y, w, h = struct.unpack(">BHHHH", msg[1:10])
            if not incremental and self.ext:
                return [self.desktop_size(0, 0)]  # like QEMU: a full request also tells the size (and gets the picture)
            if not incremental:
                return [self.update(x, y, w, h)]
            if self.dirty:
                x0, y0, x1, y1 = self.dirty
                return [self.update(x0, y0, x1 - x0, y1 - y0)]
            self.want = True
        elif kind == 4:  # KeyEvent
            down, keysym = struct.unpack(">B2xI", msg[1:8])
            self.record("key", down=bool(down), keysym=keysym)
            log.info("vnc %s: key %#x %s", self.name, keysym, "down" if down else "up")
            if down:
                i = self.keys % 28
                self.keys += 1
                self.mark(6 + i * 11, 170, 10, ((keysym * 37) % 200 + 55, (keysym * 91) % 200 + 55, (keysym * 53) % 200 + 55))
        elif kind == 5:  # PointerEvent
            mask, x, y = struct.unpack(">BHH", msg[1:6])
            self.record("pointer", mask=mask, x=x, y=y)
            if mask & 1 and not self.mask & 1:
                self.counts["click"] += 1
                log.info("vnc %s: click at %d,%d", self.name, x, y)
                self.mark(x - 6, y - 6, 12, (230, 30, 30))
            self.mask = mask
            self.move_cross(x, y)
        elif kind == 6:  # ClientCutText
            text = msg[8:].decode("latin-1")
            self.record("cut", text=text)
            log.info("vnc %s: clipboard %r", self.name, text)
            self.mark(self.W - 18, 66, 12, (0, 220, 220))
        if self.want and self.dirty:
            x0, y0, x1, y1 = self.dirty
            return [self.update(x0, y0, x1 - x0, y1 - y0)]
        return []


async def vnc_screen(request, ws, node_id, name):
    """The console of a node with console_type vnc: the raw RFB stream in binary frames, both ways."""
    rfb = FakeRfb(name)
    request.app["vnc"][node_id] = rfb
    await ws.send_bytes(b"RFB 003.008\n")
    async for msg in ws:
        if msg.type != WSMsgType.BINARY:
            continue  # RFB has no text frames
        try:
            frames = rfb.feed(msg.data)
        except ProtocolError as exc:
            log.warning("vnc %s: %s", name, exc)
            await ws.close(code=1002)
            break
        for frame in frames:
            await ws.send_bytes(frame)
    return ws


async def mock_vnc(request):
    rfb = request.app["vnc"].get(request.match_info["node"])
    if rfb is None:
        return error(404, "node_not_found", "No screen was opened on this node yet")
    return web.json_response({"stage": rfb.stage, "size": [rfb.W, rfb.H], "keys": rfb.keys, "counts": rfb.counts,
                              "events": rfb.events[-50:]})


# ---------------------------------------------------------------- поддельный Lab Slot
async def slot_console(request):
    m: Manager = request.app["m"]
    protocols = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
    node_id = request.match_info["node"]
    name, _ = m.node_name(node_id)
    if "lab-slot" not in protocols or f"bearer.{CONSOLE_TOKEN}" not in protocols or not name \
            or node_id in m.stopped_nodes:
        return web.Response(status=403)
    ws = web.WebSocketResponse(protocols=("lab-slot",))
    await ws.prepare(request)
    request.app["consoles"].setdefault(node_id, set()).add(ws)
    if m.node_console(node_id) == "vnc":
        try:
            return await vnc_screen(request, ws, node_id, name)
        finally:
            request.app["consoles"][node_id].discard(ws)
    # Режимы IOS настолько, насколько их видит клавиатура консоли: приглашение меняется, команды — эхо.
    modes = [""]  # "", "config", "config-if", "config-router"...
    priv = [True]

    def prompt():
        mode = f"({modes[-1]})" if modes[-1] else ""
        return f"{name}{mode}{'#' if priv[0] else '>'}".encode()

    def run(cmd):
        word = cmd.split()[0].lower() if cmd else ""
        if word == "enable":
            priv[0] = True
        elif word == "disable":
            priv[0], modes[:] = False, [""]
        elif cmd.lower() in ("configure terminal", "conf t") and priv[0] and not modes[-1]:
            modes.append("config")
        elif word in ("interface", "int") and modes[-1].startswith("config"):
            modes[1:] = ["config", "config-if"]
        elif word == "router" and modes[-1].startswith("config"):
            modes[1:] = ["config", "config-router"]
        elif word == "exit" and len(modes) > 1:
            modes.pop()
        elif word == "end":
            modes[:] = [""]
        elif cmd.lower() in ("write memory", "write", "wr", "copy running-config startup-config") and priv[0]:
            return "\r\nBuilding configuration...\r\n[OK]"
        elif cmd:
            return f"\r\n% mock {name}: {cmd}"
        return ""

    line = ""
    await ws.send_bytes(b"\r\n" + prompt())
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue  # размер окна и прочие бинарные кадры слот не понимает
            for ch in msg.data:
                if ch in "\r\n":
                    cmd, line = line.strip(), ""
                    if cmd == "poweroff":
                        m.stopped_nodes.add(node_id)
                        for session in m.sessions:
                            if session.status() == 'running' and any(
                                n['node_id'] == node_id for n in m.labs[session.key]['doc']['topology']['nodes']
                            ):
                                session.fail = {'code': 'SLOT_LAB_FAILED', 'retryable': True,
                                                'message': 'Required node stopped or missing'}
                        await ws.close()
                        return ws
                    if cmd == "reload":
                        await ws.close()
                        return ws
                    await ws.send_bytes(run(cmd).encode() + b"\r\n" + prompt())
                elif ch in "\x7f\b":
                    if line:
                        line = line[:-1]
                        await ws.send_bytes(b"\b \b")
                elif ch == "\x15":
                    await ws.send_bytes(b"\b \b" * len(line))
                    line = ""
                elif ch == "\x1a":
                    line = ""
                    modes[:] = [""]
                    await ws.send_bytes(b"^Z\r\n" + prompt())
                elif ch >= " ":
                    line += ch
                    await ws.send_bytes(ch.encode())
    finally:
        request.app["consoles"][node_id].discard(ws)
    return ws


def make_apps():
    manager = Manager()
    consoles = {}
    api = web.Application()
    vnc = {}  # node_id → FakeRfb of the last screen opened on it
    api["m"], api["consoles"], api["vnc"] = manager, consoles, vnc
    api['capture_tasks'] = set()
    api.router.add_post('/mock/shutdown-fail', mock_shutdown_failure)
    api.router.add_post('/mock/capture-fail/{mode}', mock_capture_failure)
    api.router.add_post('/api/v1/sessions/{sid}/capture', image_capture)
    api.router.add_get('/api/v1/sessions/{sid}/capture', image_capture)
    api.router.add_patch('/api/v1/images/{image}', image_patch)
    api.router.add_get("/api/v1/info", info)
    api.router.add_post("/mock/setup/fail-next", mock_setup_fail_next)
    api.router.add_get("/api/v1/maintenance", maintenance)
    api.router.add_post("/mock/maintenance/{mode:on|off}", mock_maintenance)
    api.router.add_post("/api/v1/purges", purge)
    api.router.add_post("/api/v1/purges/reconcile", reconcile)
    api.router.add_get("/api/v1/labs", list_labs)
    api.router.add_get("/api/v1/images", images)
    api.router.add_post("/api/v1/labs/validate", validate_lab)
    api.router.add_get("/api/v1/labs/{ref}/topology", lab_topology)
    api.router.add_get("/api/v1/sessions", find_session)
    api.router.add_get("/api/v1/live-sessions", live_sessions)
    api.router.add_get("/api/v1/slot-history", slot_history)
    api.router.add_post("/api/v1/slot-history", slot_history)
    api.router.add_get("/api/v1/student-directories", student_directories)
    api.router.add_post("/api/v1/sessions", create_session)
    api.router.add_get("/api/v1/sessions/{sid}", get_session)
    api.router.add_post("/api/v1/sessions/{sid}/stop", stop_session)
    api.router.add_post("/api/v1/sessions/{sid}/console-tickets", console_ticket)
    api.router.add_post("/api/v1/sessions/{sid}/activity-tickets", activity_ticket)
    api.router.add_get("/api/v1/sessions/{sid}/state", session_facts)
    api.router.add_post("/api/v1/sessions/{sid}/state/refresh", refresh_facts)
    api.router.add_post("/api/v1/sessions/{sid}/checks", start_check)
    api.router.add_post("/api/v1/forecasts", forecasts)
    api.router.add_get("/api/v1/sessions/{sid}/checks", list_checks)
    api.router.add_get("/api/v1/sessions/{sid}/checks/{run}", get_check)
    api.router.add_post("/mock/checks/next", mock_check_next)
    api.router.add_post("/api/v1/checks/validate", validate_checks)
    api.router.add_put("/api/v1/sessions/{sid}/checks-definition", put_checks_definition)
    api.router.add_post("/mock/checks-definition/next", mock_checks_definition_next)
    api.router.add_post("/api/v1/sessions/{sid}/iso", start_iso)
    api.router.add_get("/api/v1/sessions/{sid}/iso/{op}", get_iso)
    api.router.add_post("/mock/iso/next", mock_iso_next)
    api.router.add_post("/mock/nodes/{node}/{action:stop|start}", mock_node)
    api.router.add_post("/mock/fail-next", mock_fail_next)
    api.router.add_post("/mock/stale/{mode:on|off}", mock_stale)
    api.router.add_post("/mock/facts/nodes/{node}/{action:fail|ok}", mock_facts_node)
    api.router.add_post("/mock/facts/stall/{mode:on|off}", mock_facts_stall)
    api.router.add_get("/mock/vnc/{node}", mock_vnc)

    async def http_session(app):
        app["http"] = ClientSession()
        yield
        tasks = list(app['capture_tasks'])
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await app["http"].close()

    api.cleanup_ctx.append(http_session)
    slot = web.Application()
    slot["m"], slot["consoles"], slot["vnc"] = manager, consoles, vnc
    slot.router.add_get("/v1/console/{project}/{node}", slot_console)
    return api, slot


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    api, slot = make_apps()
    runners = [web.AppRunner(api), web.AppRunner(slot)]
    for runner, port in zip(runners, (PORT, SLOT_PORT)):
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("API on :%s, fake Lab Slot on :%s, labs: %s", PORT, SLOT_PORT, ", ".join(api["m"].labs) or "none")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
