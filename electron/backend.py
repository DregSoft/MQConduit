import contextlib
from collections import deque
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

output_lock = threading.Lock()
stopping = threading.Event()
mqtt_generation_lock = threading.Lock()
local_broker_lifecycle_lock = threading.Lock()
mqtt_generation = 0


def emit(event_type, **payload):
    with output_lock:
        print(json.dumps({"type": event_type, **payload}), flush=True)


with contextlib.redirect_stdout(sys.stderr):
    import globals as app_globals
    import osc2ascript
    import modules.apiServer as api_server
    import modules.mqttPubSub as mqtt_backend
    import modules.localMqttBroker as local_mqtt_backend
    from modules import appControl
    from modules import permissions
    from modules.passwordVault import PasswordStoreError, is_encrypted


local_broker = local_mqtt_backend.LocalMqttBroker(
    lambda message: emit("log", source="Local MQTT", message=message)
)


def list_interfaces():
    try:
        import psutil
        stats = psutil.net_if_stats()
        found = []
        for name, addresses in psutil.net_if_addrs().items():
            if name in stats and not stats[name].isup:
                continue
            for address in addresses:
                if address.family == socket.AF_INET and not address.address.startswith('127.'):
                    found.append({"name": name, "address": address.address})
                    break
        return sorted(found, key=lambda item: item["name"])
    except Exception as error:
        emit("error", source="Settings", message=f"Could not list network interfaces: {error}")
        return []


ALL_INTERFACES = "*"


def default_route_address():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            # Connecting a UDP socket sends nothing; it only selects the outgoing route.
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
    except OSError:
        return None


def default_interface_name():
    address = default_route_address()
    for item in list_interfaces():
        if item["address"] == address:
            return item["name"]
    return None


def bind_address(ip):
    # "0.0.0.0" means network access is allowed; narrow it to the chosen interface.
    interface = app_globals.configCLASS.network_interface
    if ip != "0.0.0.0" or interface == ALL_INTERFACES:
        return ip
    if not interface:
        return default_route_address() or ip
    for item in list_interfaces():
        if item["name"] == interface:
            return item["address"]
    emit("error", source="Settings", message=f"Network interface {interface} not found; listening on localhost only")
    return "127.0.0.1"


def listen_addresses(ip):
    # Keep localhost for clients on this computer (e.g. Companion) and add the chosen interface for other devices.
    address = bind_address(ip)
    if address in ("0.0.0.0", "127.0.0.1"):
        return (address,)
    return ("127.0.0.1", address)


def local_broker_addresses():
    return listen_addresses("0.0.0.0")


def stored_password(stored):
    """Plain text of a saved password for the Settings form; empty if it is unset or cannot be read."""
    try:
        return app_globals.passwordVault.read(stored)
    except PasswordStoreError:
        return ''


def current_settings():
    config = app_globals.configCLASS
    return {
        "mqtt_password": stored_password(config.mqtt_paswd),
        "local_mqtt_password": stored_password(config.local_mqtt_paswd),
        "osc_password": stored_password(config.osc_paswd),
        "api_password": stored_password(config.api_paswd),
        "mqtt": config.mqtt,
        "mqtt_broker": config.mqtt_broker,
        "mqtt_port": config.mqtt_port,
        "mqtt_user": config.mqtt_user,
        "mqtt_password_configured": bool(config.mqtt_paswd),
        "local_mqtt": config.local_mqtt,
        "local_mqtt_port": config.local_mqtt_port,
        "local_mqtt_user": config.local_mqtt_user,
        "local_mqtt_password_configured": bool(config.local_mqtt_paswd),
        "osc": config.osc,
        "osc_running": bool(osc2ascript.oscRunning),
        "osc_ip": config.osc_ip,
        "osc_port": config.osc_port,
        "osc_password_configured": bool(config.osc_paswd),
        "api": config.api,
        "api_port": config.api_port,
        "api_running": bool(getattr(api_server.start_api_server, "server", None)),
        "api_ip": config.api_ip,
        "network_interface": config.network_interface,
        "api_password_configured": bool(config.api_paswd),
        "named_coords_file": config.named_coords_file,
        "click_mode": config.click_mode,
        "restore_window": config.restore_window,
        "default_named_coords_file": os.path.join(app_globals.path2Coords, "namedCoords.json"),
        "version": app_globals.VERSION_NUMBER,
    }


def start_services():
    config = app_globals.configCLASS
    threading.Thread(target=monitor_named_coords, daemon=True).start()
    if config.osc:
        threading.Thread(target=osc2ascript.start_osc_server, args=(listen_addresses(config.osc_ip), config.osc_port), daemon=True).start()
    else:
        emit("log", source="OSC", message="OSC listener disabled in settings")
    if config.api:
        threading.Thread(target=api_server.start_api_server, args=(listen_addresses(config.api_ip), config.api_port, get_api_password, get_api_status), daemon=True).start()
    else:
        emit("log", source="API", message="API listener disabled in settings")
    configure_mqtt()
    osc2ascript.startPermissions()


def get_api_status():
    config = app_globals.configCLASS
    status = {
        "version": app_globals.VERSION_NUMBER,
        "mqtt_enabled": bool(config.mqtt),
        "mqtt_connected": bool(getattr(mqtt_backend, "mqttRunning", False)),
        "osc_enabled": bool(config.osc),
        "api_enabled": bool(config.api),
    }
    manager = osc2ascript.permissionsManager()
    status["permission_mode"] = manager.store.get_mode()
    status["held"] = manager.held_count()
    return status


def get_api_password():
    return app_globals.passwordVault.read(app_globals.configCLASS.api_paswd)


def configure_mqtt():
    global mqtt_generation
    with mqtt_generation_lock:
        mqtt_generation += 1
        generation = mqtt_generation
    local_broker.cancel()
    config = app_globals.configCLASS
    if config.local_mqtt:
        threading.Thread(target=run_local_mqtt, args=(generation,), daemon=True).start()
    else:
        with local_broker_lifecycle_lock:
            if not is_current_mqtt_generation(generation):
                return
            local_broker.stop()
        if not is_current_mqtt_generation(generation):
            return
        if config.mqtt:
            try:
                password = app_globals.passwordVault.read(config.mqtt_paswd)
            except PasswordStoreError as error:
                emit("error", source="MQTT", message=f"MQTT did not connect: {error}")
                return
            set_mqtt_client(config.mqtt_broker, int(config.mqtt_port), config.mqtt_user, password or None)
            threading.Thread(target=mqtt_backend.connectBroker, daemon=True).start()
        else:
            emit("log", source="MQTT", message="MQTT connection disabled in settings")


def run_local_mqtt(generation):
    config = app_globals.configCLASS
    with local_broker_lifecycle_lock:
        if not is_current_mqtt_generation(generation) or not config.local_mqtt:
            return
        try:
            password = app_globals.passwordVault.read(app_globals.configCLASS.local_mqtt_paswd)
            local_broker.start(
                int(config.local_mqtt_port),
                config.local_mqtt_user,
                password,
                Path(app_globals.path2config) / 'local-mqtt',
                local_broker_addresses(),
            )
            if not is_current_mqtt_generation(generation) or not config.local_mqtt:
                local_broker.stop()
                return
            set_mqtt_client('127.0.0.1', int(config.local_mqtt_port), config.local_mqtt_user, password)
            mqtt_backend.connectBroker()
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            if is_current_mqtt_generation(generation):
                emit("error", source="Local MQTT", message=str(error))


def is_current_mqtt_generation(generation):
    with mqtt_generation_lock:
        return generation == mqtt_generation


def set_mqtt_client(address, port, username, password):
    mqtt_backend.broker_address = address
    mqtt_backend.broker_port = int(port)
    mqtt_backend.username = username
    mqtt_backend.password = password
    mqtt_backend.client.username_pw_set(username, password)


def reconnect_mqtt(restart_local_broker=False):
    try:
        mqtt_backend.client.disconnect()
    except (OSError, RuntimeError, ValueError) as error:
        emit("error", source="MQTT", message=f"Could not disconnect the previous MQTT client: {error}")
    try:
        mqtt_backend.client.loop_stop()
    except (RuntimeError, ValueError) as error:
        emit("error", source="MQTT", message=f"Could not stop the previous MQTT client loop: {error}")

    config = app_globals.configCLASS
    if config.local_mqtt and not restart_local_broker and local_broker.running:
        # A running broker was started with this password, so the key is already loaded.
        password = app_globals.passwordVault.read(app_globals.configCLASS.local_mqtt_paswd)
        set_mqtt_client('127.0.0.1', int(config.local_mqtt_port), config.local_mqtt_user, password)
        threading.Thread(target=mqtt_backend.connectBroker, daemon=True).start()
    else:
        configure_mqtt()
    mqtt_backend.mqtt_config = osc2ascript.open_config()
    emit("log", source="MQTT", message="Reconnect requested")


def named_coords_signature(file_path):
    try:
        stat = Path(file_path).stat()
        return stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        return None
    except OSError as error:
        return "error", error.errno, error.strerror


def monitor_named_coords():
    previous_path = app_globals.configCLASS.named_coords_file
    previous_signature = named_coords_signature(previous_path)
    while not stopping.wait(1):
        file_path = app_globals.configCLASS.named_coords_file
        signature = named_coords_signature(file_path)
        if file_path == previous_path and signature == previous_signature:
            continue
        previous_path = file_path
        previous_signature = signature
        if signature is None:
            emit("error", source="Settings", message=f"Named coordinates file not found: {file_path}")
            continue
        if isinstance(signature, tuple) and signature[0] == "error":
            emit("error", source="Settings", message=f"Could not check named coordinates file: {signature[2]}")
            continue
        try:
            count = osc2ascript.reloadNamedCoords()
            if count is None:
                emit("error", source="Settings", message=f"Named coordinates file could not be loaded: {file_path}")
            else:
                emit("log", source="Settings", message=f"Loaded {count} named coordinates from {file_path}")
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
            emit("error", source="Settings", message=f"Could not reload named coordinates: {error}")


def apply_listener_changes(api_before, osc_before):
    config = app_globals.configCLASS
    if api_before != (config.api, config.api_ip, config.api_port, config.network_interface):
        api_server.stop_api_server()
        if config.api:
            api_server.start_api_server(listen_addresses(config.api_ip), config.api_port, get_api_password, get_api_status)
        else:
            emit("log", source="API", message="API listener disabled in settings")
    if osc_before != (config.osc, config.osc_ip, config.osc_port, config.network_interface):
        osc2ascript.stop_osc_server()
        if config.osc:
            threading.Thread(target=osc2ascript.start_osc_server, args=(listen_addresses(config.osc_ip), config.osc_port), daemon=True).start()
        else:
            emit("log", source="OSC", message="OSC listener disabled in settings")


def set_network_interface(name):
    config = app_globals.configCLASS
    api_before = (config.api, config.api_ip, config.api_port, config.network_interface)
    osc_before = (config.osc, config.osc_ip, config.osc_port, config.network_interface)
    config.network_interface = str(name or "").strip()
    config.write_config()
    apply_listener_changes(api_before, osc_before)
    if config.local_mqtt and api_before[3] != config.network_interface:
        reconnect_mqtt(restart_local_broker=True)
    emit("settings", settings=current_settings())
    emit("log", source="Settings", message=f"Network interface set to {config.network_interface or 'all interfaces'}")


def save_settings(values):
    config = app_globals.configCLASS
    app_globals.passwordVault.unlock()
    try:
        mqtt_before = config.mqtt
        remote_mqtt_before = (config.mqtt_broker, config.mqtt_port, config.mqtt_user, config.mqtt_paswd)
        api_before = (config.api, config.api_ip, config.api_port, config.network_interface)
        osc_before = (config.osc, config.osc_ip, config.osc_port, config.network_interface)
        local_mqtt_before = (
            config.local_mqtt,
            config.local_mqtt_port,
            config.local_mqtt_user,
            config.local_mqtt_paswd,
        )
        config.mqtt = bool(values["mqtt"])
        config.mqtt_broker = str(values["mqtt_broker"]).strip()
        mqtt_port = str(values["mqtt_port"]).strip()
        if mqtt_port:
            config.mqtt_port = int(mqtt_port)
        config.mqtt_user = str(values["mqtt_user"])
        mqtt_password = str(values["mqtt_password"])
        if mqtt_password:
            config.mqtt_paswd = app_globals.passwordVault.encrypt(mqtt_password)
        config.local_mqtt = bool(values["local_mqtt"])
        local_mqtt_port = str(values["local_mqtt_port"]).strip()
        if local_mqtt_port:
            config.local_mqtt_port = int(local_mqtt_port)
        config.local_mqtt_user = str(values["local_mqtt_user"]).strip()
        local_mqtt_password = str(values["local_mqtt_password"])
        if local_mqtt_password:
            config.local_mqtt_paswd = app_globals.passwordVault.encrypt(local_mqtt_password)
        elif config.local_mqtt_paswd and not is_encrypted(config.local_mqtt_paswd):
            config.local_mqtt_paswd = app_globals.passwordVault.encrypt(config.local_mqtt_paswd)
        config.osc = bool(values["osc"])
        config.osc_ip = "0.0.0.0" if bool(values["allow_osc_network"]) else "127.0.0.1"
        osc_port = str(values["osc_port"]).strip()
        if osc_port:
            config.osc_port = int(osc_port)
        osc_password = str(values["osc_password"])
        if values.get("clear_osc_password"):
            config.osc_paswd = ''
        elif osc_password:
            config.osc_paswd = app_globals.passwordVault.encrypt(osc_password)
        config.api = bool(values["api"])
        config.api_ip = "0.0.0.0" if bool(values["allow_api_network"]) else "127.0.0.1"
        api_port = str(values["api_port"]).strip()
        if api_port:
            config.api_port = int(api_port)
        api_password = str(values["api_password"])
        if values.get("clear_api_password"):
            config.api_paswd = ''
        elif api_password:
            config.api_paswd = app_globals.passwordVault.encrypt(api_password)
        named_coords_file = str(values["named_coords_file"]).strip()
        if not named_coords_file:
            raise ValueError("Named coordinates file path cannot be empty")
        config.named_coords_file = named_coords_file
        click_mode = str(values.get("click_mode") or config.click_mode).strip()
        if click_mode not in osc2ascript.CLICK_MODES:
            raise ValueError("App click mode must be maximize or fullscreen")
        config.click_mode = click_mode
        config.restore_window = bool(values.get("restore_window", config.restore_window))
        if (
            not 1 <= config.mqtt_port <= 65535
            or not 1 <= config.local_mqtt_port <= 65535
            or not 1 <= config.osc_port <= 65535
            or not 1 <= config.api_port <= 65535
        ):
            raise ValueError("Ports must be between 1 and 65535")
        if config.local_mqtt and (
            not config.local_mqtt_user
            or not config.local_mqtt_paswd
        ):
            raise ValueError("Set a local MQTT username and password before enabling the local broker")
        if config.local_mqtt and (
            ':' in config.local_mqtt_user
            or any(char in config.local_mqtt_user for char in '\r\n')
        ):
            raise ValueError("Local MQTT username cannot contain a colon or newline")
        if config.local_mqtt and any(char in local_mqtt_password for char in '\r\n'):
            raise ValueError("Local MQTT password cannot contain a newline")
        config.write_config()
        emit("settings-saved", settings=current_settings())
        apply_listener_changes(api_before, osc_before)
        local_mqtt_after = (
            config.local_mqtt,
            config.local_mqtt_port,
            config.local_mqtt_user,
            config.local_mqtt_paswd,
        )
        if mqtt_before != config.mqtt or (
            local_mqtt_before != local_mqtt_after and (local_mqtt_before[0] or config.local_mqtt)
        ) or (
            config.mqtt and not config.local_mqtt
            and remote_mqtt_before != (config.mqtt_broker, config.mqtt_port, config.mqtt_user, config.mqtt_paswd)
        ):
            reconnect_mqtt(restart_local_broker=True)
        emit("log", source="Settings", message="Settings saved. MQTT, OSC and API changes apply immediately.")
    except (KeyError, OSError, PasswordStoreError, TypeError, ValueError) as error:
        emit("error", source="Settings", message=str(error))


HOST_CACHE_SECONDS = 600
host_lookups = {}
host_results = deque()


def lookup_host(address):
    """Reverse-resolve a sender's address off the event loop; the result arrives through host_results."""
    seen = host_lookups.get(address)
    if seen is not None and time.monotonic() - seen < HOST_CACHE_SECONDS:
        return
    host_lookups[address] = time.monotonic()

    def resolve():
        try:
            name = socket.gethostbyaddr(address)[0].split('.')[0]
        except (OSError, UnicodeError):
            name = ''
        host_results.append((address, name))

    threading.Thread(target=resolve, daemon=True).start()


PERMISSION_RETURN_WORDS = {"held": "Held", "blocked": "Blocked", "dropped": "Dropped"}


def drain_permission_events():
    """Turn the permission manager's events into window events, log lines and short lines on the MQTT return topic.
    None of them carry typed text. The prompt list is sent once per call, however many prompt events there were."""
    try:
        events = osc2ascript.permissionsManager().take_events()
    except Exception as error:
        emit("error", source="Permissions", message=f"Could not read permission events: {type(error).__name__}")
        return
    prompts_changed = False
    for event in events:
        kind = event["kind"]
        if kind == "prompt":
            prompts_changed = True
            continue
        if kind == "error":
            emit("error", source="Permissions", message=event["text"])
            continue
        emit("log", source="Permissions", message=event["text"])
        word = PERMISSION_RETURN_WORDS.get(kind)
        if word and event.get("type") and event.get("source"):
            app_globals.pubQueue.append(["return", f"{word}: {event['type']} from {event['source']}"])
    if prompts_changed:
        emit_permission_prompts()


def emit_permission_prompts():
    emit("permission-prompts", prompts=osc2ascript.permissionsManager().prompts())


def permission_rules_for_window(manager):
    """The rules without their detail (which can be a keyed hash of typed text); the file key is never included."""
    rules = manager.store.list_rules(manager.context)
    return [{key: value for key, value in rule.items() if key != "detail"} for rule in rules]


def emit_permission_rules():
    manager = osc2ascript.permissionsManager()
    emit("permission-rules", mode=manager.store.get_mode(), rules=permission_rules_for_window(manager))


def valid_id(value):
    return isinstance(value, int) and not isinstance(value, bool)


def handle_permission_command(command, message):
    """The permission commands from the window. Bad input gets an error event and nothing else."""
    manager = osc2ascript.permissionsManager()
    if command == "get-permission-prompts":
        emit_permission_prompts()
    elif command == "permission-answer":
        prompt_id, choice = message.get("id"), message.get("choice")
        if not valid_id(prompt_id) or not isinstance(choice, str):
            emit("error", source="Permissions", message="Bad permission answer")
            return
        result = manager.answer(prompt_id, choice)
        emit("permission-answer-result", id=prompt_id, ok=bool(result["ok"]), reason=str(result["reason"]))
        emit_permission_prompts()
        if result["ok"] and choice not in ("once", "block_once"):
            emit_permission_rules()    # a saving choice added a rule
    elif command == "reveal-permission-text":
        prompt_id = message.get("id")
        if not valid_id(prompt_id):
            emit("error", source="Permissions", message="Bad permission request")
            return
        emit("permission-text", id=prompt_id, text=manager.reveal(prompt_id))
    elif command == "get-permission-rules":
        emit_permission_rules()
    elif command == "remove-permission-rule":
        rule_id = message.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            emit("error", source="Permissions", message="Bad permission rule")
            return
        if manager.store.remove_rule(rule_id):
            emit("log", source="Permissions", message="Removed a permission rule")
        emit_permission_rules()
    elif command == "set-permission-mode":
        mode = message.get("mode")
        if mode not in permissions.MODES:
            emit("error", source="Permissions", message="Mode must be ask, allow or block")
            return
        manager.set_mode(mode)
        emit("log", source="Permissions", message=f"Permission mode set to {mode}")
        emit_permission_rules()
        emit_permission_prompts()


PERMISSION_COMMANDS = ("get-permission-prompts", "permission-answer", "reveal-permission-text",
                       "get-permission-rules", "remove-permission-rule", "set-permission-mode")


def drain_events():
    last_session_counts = None
    next_session_check = 0.0
    streams = (
        ("MQTT", mqtt_backend.mqttQueue),
        ("OSC", osc2ascript.oscQueue),
        ("API", api_server.apiQueue),
        ("Action", osc2ascript.commandQueue),
        ("Error", app_globals.errorQueue),
    )
    while not stopping.is_set():
        for name, queue in streams:
            while queue:
                try:
                    message = queue.popleft()
                except IndexError:
                    break
                if message:
                    if name == "MQTT" and str(message).startswith("MQTT connection lost"):
                        emit("error", source=name, message=str(message))
                    else:
                        emit("status", source=name, message=str(message))
        while app_globals.noticeQueue:
            emit("log", source="Settings", message=app_globals.noticeQueue.popleft())
        while app_globals.peerQueue:
            try:
                source, address = app_globals.peerQueue.popleft()
            except IndexError:
                break
            emit("peer", source=source, address=address)
            lookup_host(address)
        while host_results:
            try:
                address, name = host_results.popleft()
            except IndexError:
                break
            emit("peer-host", address=address, host=name)
        if time.monotonic() >= next_session_check:
            next_session_check = time.monotonic() + 5
            counts = {"OSC": osc2ascript.oscSessions.count() + osc2ascript.oscConnections.count(), "API": api_server.sessions.count()}
            if counts != last_session_counts:
                last_session_counts = counts
                emit("sessions", counts=counts)
        drain_permission_events()
        mqtt_backend.drainPublishQueue()
        while appControl.suggestionQueue:
            try:
                suggestion = appControl.suggestionQueue.popleft()
            except IndexError:
                break
            match = suggestion["suggestion"]
            emit("app-suggestion", requested=suggestion["requested"], name=match["name"] if match else None)
        while osc2ascript.helpQueue:
            try:
                osc2ascript.helpQueue.popleft()
            except IndexError:
                break
            emit("show-help")
        time.sleep(0.25)


def run_pending_action(requested):
    """Run the action that failed because ``requested`` wasn't found, now that it has a match. It runs on its own
    thread, like an incoming action, so a slow app start doesn't hold up the window's commands."""
    pending = appControl.take_pending_action(requested)
    if not pending:
        return
    address, source = pending
    emit("log", source="Settings", message=f"Running {osc2ascript.loggedOSCAddress(address)}")

    def run():
        try:
            # the first pass already decided, so it is not asked again
            osc2ascript.parseIncomingOSC(address, source=source, checked=True)
        except Exception:
            pass  # parseIncomingOSC has already reported it

    threading.Thread(target=run, daemon=True).start()


def app_alias_list():
    """Saved app-name matches for the Settings list, sorted by the requested name."""
    return [{"requested": requested, "name": record.get("name", ""), "path": record.get("path") or record.get("launch") or ""}
            for requested, record in sorted(appControl.aliases.all().items(), key=lambda item: item[0].lower())]


def handle_command(message):
    command = message.get("command")
    if command in PERMISSION_COMMANDS:
        handle_permission_command(command, message)
    elif command == "get-settings":
        emit("settings", settings=current_settings())
    elif command == "list-interfaces":
        emit("interfaces", interfaces=list_interfaces(), default=default_interface_name())
    elif command == "set-network-interface":
        set_network_interface(message.get("interface", ""))
    elif command == "save-settings":
        save_settings(message.get("settings", {}))
    elif command == "reconnect-mqtt":
        app_globals.passwordVault.unlock()
        reconnect_mqtt(restart_local_broker=bool(message.get("restart_local_broker", False)))
    elif command == "get-app-aliases":
        emit("app-aliases", aliases=app_alias_list())
    elif command == "accept-app-match":
        requested = str(message.get("requested", ""))
        record = appControl.accept_match(requested)
        if record:
            emit("log", source="Settings", message=f'"{requested}" will use {record["name"]} from now on')
            if message.get("run_pending"):
                run_pending_action(requested)
        else:
            emit("error", source="Settings", message=f'No suggestion waiting for "{requested}"; send the action again')
        emit("app-aliases", aliases=app_alias_list())
        emit_permission_rules()    # a changed match can change which rules need approving again
    elif command == "choose-app-match":
        requested = str(message.get("requested", ""))
        try:
            record = appControl.choose_match(requested, str(message.get("path", "")))
            emit("log", source="Settings", message=f'"{requested}" will use {record["name"]} from now on')
            if message.get("run_pending"):
                run_pending_action(requested)
        except appControl.AppControlError as error:
            emit("error", source="Settings", message=str(error))
        emit("app-aliases", aliases=app_alias_list())
        emit_permission_rules()
    elif command == "dismiss-app-match":
        appControl.drop_pending_action(str(message.get("requested", "")))
    elif command == "remove-app-alias":
        requested = str(message.get("requested", ""))
        if appControl.remove_alias(requested):
            emit("log", source="Settings", message=f'Removed the saved match for "{requested}"')
        emit("app-aliases", aliases=app_alias_list())
        emit_permission_rules()
    elif command == "shutdown":
        stopping.set()
        osc2ascript.stopPermissions()
        local_broker.cancel()
        with local_broker_lifecycle_lock:
            local_broker.stop()


def main():
    threading.Thread(target=drain_events, daemon=True).start()
    emit("backend-ready", settings=current_settings())
    emit("app-aliases", aliases=app_alias_list())
    start_services()
    for line in sys.stdin:
        try:
            handle_command(json.loads(line))
        except (json.JSONDecodeError, TypeError) as error:
            emit("error", source="Backend", message=str(error))
        except Exception as error:
            # a bad message must not end the command loop
            emit("error", source="Backend", message=f"Could not handle a message: {type(error).__name__}")
        if stopping.is_set():
            break


if __name__ == "__main__":
    main()