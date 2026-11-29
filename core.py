# -*- coding: utf-8 -*-
"""
core.py - ядро лаунчера (без GUI).
Совместимо с Python 3.4 (последний Python, который ставится на Windows XP).
Поэтому здесь НЕТ f-строк, subprocess.run, {**a}, аннотаций переменных и т.п.
"""
import os
import sys
import re
import json
import ssl
import uuid
import time
import shutil
import hashlib
import platform
import zipfile
import threading
import subprocess
import urllib.request as urlreq
from urllib.error import HTTPError
from concurrent.futures import ThreadPoolExecutor

LAUNCHER_NAME = "HybridXPLauncher"
LAUNCHER_VERSION = "1.0"
UA = "HybridXPLauncher/1.0 (Windows XP/7 compatible)"

MANIFEST_URL = "https://launchermeta.mojang.com/mc/game/version_manifest_v2.json"
ASSETS_URL = "https://resources.download.minecraft.net/"
LIBS_URL = "https://libraries.minecraft.net/"
ELY_AUTH = "https://authserver.ely.by/auth/"
INJECTOR_META = "https://authlib-injector.yushi.moe/artifact/latest.json"

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000


# --------------------------------------------------------------------------
# Пути (портативный режим: всё лежит рядом с лаунчером)
# --------------------------------------------------------------------------
def base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


class Paths(object):
    def __init__(self, root=None):
        self.root = root or os.path.join(base_dir(), "data")
        self.mc = os.path.join(self.root, "minecraft")
        self.versions = os.path.join(self.mc, "versions")
        self.libraries = os.path.join(self.mc, "libraries")
        self.assets = os.path.join(self.mc, "assets")
        self.runtime = os.path.join(self.root, "runtime")
        self.settings = os.path.join(self.root, "settings.json")
        self.injector = os.path.join(self.root, "authlib-injector.jar")
        self.cacert = os.path.join(self.root, "cacert.pem")

    def ensure(self):
        for d in (self.root, self.mc, self.versions, self.libraries,
                  self.assets, self.runtime):
            if not os.path.isdir(d):
                os.makedirs(d)
        prof = os.path.join(self.mc, "launcher_profiles.json")
        if not os.path.exists(prof):  # нужен некоторым установщикам (Forge и т.п.)
            with open(prof, "w") as f:
                f.write('{"profiles":{},"version":3}')


# --------------------------------------------------------------------------
# HTTP (с поддержкой своего cacert.pem - на XP старые корневые сертификаты)
# --------------------------------------------------------------------------
_ctx_cache = {}


def _ssl_context(paths):
    key = paths.cacert
    if key not in _ctx_cache:
        if os.path.isfile(paths.cacert):
            _ctx_cache[key] = ssl.create_default_context(cafile=paths.cacert)
        else:
            _ctx_cache[key] = ssl.create_default_context()
    return _ctx_cache[key]


def http_request(paths, url, data=None, timeout=30):
    headers = {"User-Agent": UA}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urlreq.Request(url, data=body, headers=headers)
    resp = urlreq.urlopen(req, timeout=timeout, context=_ssl_context(paths))
    return resp.read()


def http_json(paths, url, data=None, timeout=30):
    raw = http_request(paths, url, data, timeout)
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def sha1_file(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def file_ok(path, sha1=None, size=None):
    if not os.path.isfile(path):
        return False
    if size is not None and os.path.getsize(path) != size:
        return False
    if sha1 and sha1_file(path) != sha1:
        return False
    return True


def download_file(paths, url, dest, sha1=None, size=None, retries=3):
    if file_ok(dest, sha1, size):
        return
    d = os.path.dirname(dest)
    if not os.path.isdir(d):
        try:
            os.makedirs(d)
        except OSError:
            if not os.path.isdir(d):
                raise
    last = None
    for attempt in range(retries):
        part = dest + ".part"
        try:
            req = urlreq.Request(url, headers={"User-Agent": UA})
            resp = urlreq.urlopen(req, timeout=30, context=_ssl_context(paths))
            with open(part, "wb") as f:
                shutil.copyfileobj(resp, f, 65536)
            if sha1 and sha1_file(part) != sha1:
                raise IOError("sha1 mismatch for " + url)
            if os.path.exists(dest):
                os.remove(dest)
            os.rename(part, dest)
            return
        except Exception as e:  # noqa
            last = e
            time.sleep(1 + attempt)
    raise IOError("Не удалось скачать %s: %s" % (url, last))


def download_many(paths, tasks, report, label, workers=8):
    """tasks: список (url, dest, sha1, size). report(kind, ...)"""
    total = len(tasks)
    if total == 0:
        return
    state = {"done": 0}
    lock = threading.Lock()
    report("status", "%s (0/%d)" % (label, total))

    def work(t):
        download_file(paths, t[0], t[1], t[2], t[3])
        with lock:
            state["done"] += 1
            n = state["done"]
        if n % 5 == 0 or n == total:
            report("status", "%s (%d/%d)" % (label, n, total))
            report("progress", n, total)

    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [pool.submit(work, t) for t in tasks]
        for fu in futures:
            fu.result()  # пробросит исключение
    finally:
        pool.shutdown(wait=True)


# --------------------------------------------------------------------------
# Java: поиск, определение версии/разрядности, авто-выбор
# --------------------------------------------------------------------------
class JavaInfo(object):
    def __init__(self, path, major, is64, text=""):
        self.path = path
        self.major = major
        self.is64 = is64
        self.text = text

    def __repr__(self):
        return "Java %s (%s-bit) %s" % (self.major, 64 if self.is64 else 32, self.path)


def parse_java_version(text):
    """Возвращает (major, is64) из вывода 'java -version' или None."""
    m = re.search(r'version "([^"]+)"', text)
    if not m:
        return None
    v = m.group(1)
    if v.startswith("1."):
        parts = v.split(".")
        major = int(parts[1])
    else:
        major = int(re.match(r"\d+", v).group(0))
    is64 = ("64-Bit" in text) or ("64-bit" in text)
    return major, is64


def _run_quiet(args, timeout=15):
    kw = {}
    if IS_WIN:
        kw["creationflags"] = CREATE_NO_WINDOW
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    out = p.communicate()[0]
    return out.decode("utf-8", "replace")


def probe_java(path):
    try:
        out = _run_quiet([path, "-version"])
        r = parse_java_version(out)
        if r:
            return JavaInfo(path, r[0], r[1], out)
    except Exception:
        pass
    return None


def _registry_java_homes():
    homes = []
    if not IS_WIN:
        return homes
    try:
        import winreg
    except ImportError:
        return homes
    roots = [r"SOFTWARE\JavaSoft\Java Runtime Environment",
             r"SOFTWARE\JavaSoft\Java Development Kit",
             r"SOFTWARE\JavaSoft\JRE", r"SOFTWARE\JavaSoft\JDK",
             r"SOFTWARE\WOW6432Node\JavaSoft\Java Runtime Environment",
             r"SOFTWARE\WOW6432Node\JavaSoft\Java Development Kit"]
    for root in roots:
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
        except OSError:
            continue
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(k, i)
            except OSError:
                break
            i += 1
            try:
                sk = winreg.OpenKey(k, sub)
                homes.append(winreg.QueryValueEx(sk, "JavaHome")[0])
            except OSError:
                pass
    return homes


def find_java_candidates(paths):
    exe = "java.exe" if IS_WIN else "java"
    cands = []
    # 1) портативные Java рядом с лаунчером: data/runtime/<что-угодно>/bin/java.exe
    if os.path.isdir(paths.runtime):
        for name in sorted(os.listdir(paths.runtime)):
            p = os.path.join(paths.runtime, name, "bin", exe)
            if os.path.isfile(p):
                cands.append(p)
    # 2) JAVA_HOME
    jh = os.environ.get("JAVA_HOME")
    if jh:
        cands.append(os.path.join(jh, "bin", exe))
    # 3) реестр
    for h in _registry_java_homes():
        cands.append(os.path.join(h, "bin", exe))
    # 4) стандартные папки
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        pf = os.environ.get(env)
        if not pf:
            continue
        for vendor in ("Java", "Eclipse Adoptium", "Eclipse Foundation", "Zulu",
                       "BellSoft", "Amazon Corretto", "Microsoft", "AdoptOpenJDK"):
            vd = os.path.join(pf, vendor)
            if os.path.isdir(vd):
                for name in sorted(os.listdir(vd)):
                    cands.append(os.path.join(vd, name, "bin", exe))
    # 5) PATH
    found = shutil.which("java")
    if found:
        cands.append(found)
    seen, out = set(), []
    for c in cands:
        key = os.path.normcase(os.path.abspath(c))
        if key not in seen and os.path.isfile(c):
            seen.add(key)
            out.append(c)
    return out


def list_javas(paths):
    res = []
    for c in find_java_candidates(paths):
        info = probe_java(c)  # если java не стартует на этой ОС - отсеется здесь
        if info:
            res.append(info)
    return res


def choose_java(javas, required_major):
    """Точное совпадение лучше; иначе наименьшая из подходящих (>=); 64-bit предпочтительнее."""
    if not javas:
        return None, "Java не найдена"
    exact = [j for j in javas if j.major == required_major]
    if exact:
        exact.sort(key=lambda j: not j.is64)
        return exact[0], None
    newer = sorted([j for j in javas if j.major > required_major],
                   key=lambda j: (j.major, not j.is64))
    if newer:
        j = newer[0]
        return j, ("Нужна Java %d, использую более новую: %d (на старых версиях игры "
                   "возможны проблемы)" % (required_major, j.major))
    j = sorted(javas, key=lambda j: -j.major)[0]
    return None, ("Нужна Java %d или новее, найдена только %d" % (required_major, j.major))


# --------------------------------------------------------------------------
# Авторизация
# --------------------------------------------------------------------------
def offline_uuid(name):
    h = bytearray(hashlib.md5(("OfflinePlayer:" + name).encode("utf-8")).digest())
    h[6] = (h[6] & 0x0f) | 0x30
    h[8] = (h[8] & 0x3f) | 0x80
    return str(uuid.UUID(bytes=bytes(h))).replace("-", "")


class AuthError(Exception):
    pass


def _ely_post(paths, endpoint, data):
    try:
        return http_json(paths, ELY_AUTH + endpoint, data)
    except HTTPError as e:
        try:
            info = json.loads(e.read().decode("utf-8"))
            msg = info.get("errorMessage") or info.get("error") or str(e)
        except Exception:
            msg = str(e)
        raise AuthError(msg)


def ely_login(paths, username, password, client_token=None):
    """password можно передать как 'пароль:код_2FA'."""
    client_token = client_token or uuid.uuid4().hex
    r = _ely_post(paths, "authenticate", {
        "username": username, "password": password,
        "clientToken": client_token, "requestUser": True})
    prof = r.get("selectedProfile")
    if not prof:
        raise AuthError("На аккаунте нет профиля")
    return {"username": prof["name"], "uuid": prof["id"],
            "accessToken": r["accessToken"], "clientToken": r.get("clientToken", client_token)}


def ely_ensure_valid(paths, acc):
    """Проверяет/обновляет токен. Возвращает обновлённый acc или бросает AuthError."""
    if not acc or not acc.get("accessToken"):
        raise AuthError("Сначала войдите в Ely.by")
    try:
        _ely_post(paths, "validate", {"accessToken": acc["accessToken"]})
        return acc
    except AuthError:
        pass
    r = _ely_post(paths, "refresh", {"accessToken": acc["accessToken"],
                                      "clientToken": acc["clientToken"]})
    acc = dict(acc)
    acc["accessToken"] = r["accessToken"]
    return acc


def ensure_injector(paths, report):
    """authlib-injector нужен, чтобы Ely.by-скины работали в современных версиях."""
    if os.path.isfile(paths.injector):
        return paths.injector
    report("status", "Скачиваю authlib-injector (скины Ely.by)...")
    meta = http_json(paths, INJECTOR_META)
    download_file(paths, meta["download_url"], paths.injector)
    return paths.injector


# --------------------------------------------------------------------------
# Версии
# --------------------------------------------------------------------------
def fetch_manifest(paths):
    return http_json(paths, MANIFEST_URL)


def list_installed(paths):
    res = []
    if os.path.isdir(paths.versions):
        for name in os.listdir(paths.versions):
            if os.path.isfile(os.path.join(paths.versions, name, name + ".json")):
                res.append(name)
    return sorted(res)


def load_version_json(paths, vid, manifest=None, report=None):
    """Загружает json версии (скачивает при необходимости), разворачивает inheritsFrom."""
    jpath = os.path.join(paths.versions, vid, vid + ".json")
    if not os.path.isfile(jpath):
        if manifest is None:
            manifest = fetch_manifest(paths)
        entry = None
        for v in manifest["versions"]:
            if v["id"] == vid:
                entry = v
        if entry is None:
            raise IOError("Версия %s не найдена" % vid)
        if report:
            report("status", "Скачиваю описание версии %s..." % vid)
        download_file(paths, entry["url"], jpath, entry.get("sha1"))
    with open(jpath, "rb") as f:
        data = json.loads(f.read().decode("utf-8"))
    data["_jar_id"] = vid
    if "inheritsFrom" in data:
        parent = load_version_json(paths, data["inheritsFrom"], manifest, report)
        data = merge_versions(parent, data)
    return data


def merge_versions(parent, child):
    m = dict(parent)
    for k, v in child.items():
        if k in ("libraries",):
            continue
        if k == "arguments":
            pa = parent.get("arguments", {})
            na = {}
            for part in ("game", "jvm"):
                na[part] = list(pa.get(part, [])) + list(v.get(part, []))
            m["arguments"] = na
        else:
            m[k] = v
    m["libraries"] = list(child.get("libraries", [])) + list(parent.get("libraries", []))
    m["_jar_id"] = parent.get("_jar_id", parent.get("id"))
    return m


# --------------------------------------------------------------------------
# Правила, библиотеки, нативы
# --------------------------------------------------------------------------
def rules_ok(rules, is64, features=None, os_version=None):
    if not rules:
        return True
    features = features or {}
    os_version = os_version if os_version is not None else platform.version()
    allowed = False
    for r in rules:
        match = True
        o = r.get("os")
        if o:
            if "name" in o and o["name"] != "windows":
                match = False
            if "arch" in o:
                if o["arch"] == "x86" and is64:
                    match = False
                if o["arch"] in ("x86_64", "amd64") and not is64:
                    match = False
            if "version" in o and not re.search(o["version"], os_version):
                match = False
        if "features" in r:
            for k, v in r["features"].items():
                if bool(features.get(k, False)) != bool(v):
                    match = False
        if match:
            allowed = (r.get("action") == "allow")
    return allowed


def maven_path(name, classifier=None):
    parts = name.split(":")
    group, art, ver = parts[0], parts[1], parts[2]
    ext = "jar"
    if "@" in ver:
        ver, ext = ver.split("@")
    if len(parts) > 3 and not classifier:
        classifier = parts[3]
    fn = "%s-%s%s.%s" % (art, ver, ("-" + classifier) if classifier else "", ext)
    return "%s/%s/%s/%s" % (group.replace(".", "/"), art, ver, fn)


def resolve_libraries(paths, vjson, is64):
    """Возвращает (jar-задачи classpath, native-задачи, пути classpath)."""
    cp_tasks, native_tasks, cp = [], [], []
    for lib in vjson.get("libraries", []):
        if not rules_ok(lib.get("rules"), is64):
            continue
        dl = lib.get("downloads") or {}
        base = lib.get("url", LIBS_URL)
        if "natives" in lib:
            cls = lib["natives"].get("windows")
            if not cls:
                continue
            cls = cls.replace("${arch}", "64" if is64 else "32")
            art = (dl.get("classifiers") or {}).get(cls)
            if art is None:
                p = maven_path(lib["name"], cls)
                art = {"path": p, "url": base + p}
            dest = os.path.join(paths.libraries, art["path"].replace("/", os.sep))
            native_tasks.append(((art["url"], dest, art.get("sha1"), art.get("size")),
                                 lib.get("extract") or {}))
        else:
            art = dl.get("artifact")
            if art is None:
                p = maven_path(lib["name"])
                art = {"path": p, "url": base + p}
            if not art.get("url"):
                continue
            dest = os.path.join(paths.libraries, art["path"].replace("/", os.sep))
            cp_tasks.append((art["url"], dest, art.get("sha1"), art.get("size")))
            if dest not in cp:
                cp.append(dest)
    return cp_tasks, native_tasks, cp


def extract_natives(native_tasks, natives_dir):
    if os.path.isdir(natives_dir):
        shutil.rmtree(natives_dir, ignore_errors=True)
    os.makedirs(natives_dir)
    for task, extract in native_tasks:
        excl = extract.get("exclude", ["META-INF/"])
        with zipfile.ZipFile(task[1]) as z:
            for n in z.namelist():
                if n.endswith("/") or any(n.startswith(x) for x in excl):
                    continue
                target = os.path.join(natives_dir, os.path.basename(n))
                with z.open(n) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)


# --------------------------------------------------------------------------
# Assets
# --------------------------------------------------------------------------
def prepare_assets(paths, vjson, report):
    ai = vjson.get("assetIndex")
    if not ai:
        return "legacy", paths.assets, None
    idx_path = os.path.join(paths.assets, "indexes", ai["id"] + ".json")
    download_file(paths, ai["url"], idx_path, ai.get("sha1"))
    with open(idx_path, "rb") as f:
        idx = json.loads(f.read().decode("utf-8"))
    tasks = []
    for name, obj in idx["objects"].items():
        h = obj["hash"]
        tasks.append((ASSETS_URL + h[:2] + "/" + h,
                      os.path.join(paths.assets, "objects", h[:2], h), None, obj["size"]))
    download_many(paths, tasks, report, "Ресурсы игры")
    return ai["id"], paths.assets, idx


def copy_virtual_assets(paths, idx, target_root):
    for name, obj in idx["objects"].items():
        h = obj["hash"]
        src = os.path.join(paths.assets, "objects", h[:2], h)
        dst = os.path.join(target_root, name.replace("/", os.sep))
        if not os.path.isfile(dst):
            d = os.path.dirname(dst)
            if not os.path.isdir(d):
                os.makedirs(d)
            shutil.copyfile(src, dst)


# --------------------------------------------------------------------------
# Аргументы запуска
# --------------------------------------------------------------------------
def _expand_args(items, is64, features):
    out = []
    for it in items:
        if isinstance(it, str):
            out.append(it)
        elif rules_ok(it.get("rules"), is64, features):
            v = it.get("value")
            if isinstance(v, list):
                out.extend(v)
            elif v is not None:
                out.append(v)
    return out


def subst(arg, values):
    return re.sub(r"\$\{(\w+)\}", lambda m: str(values.get(m.group(1), "")), arg)


def build_command(vjson, java, is64, values, ram_mb, extra_jvm=None, agent=None):
    features = {}
    if "arguments" in vjson:
        jvm = _expand_args(vjson["arguments"].get("jvm", []), is64, features)
        game = _expand_args(vjson["arguments"].get("game", []), is64, features)
    else:
        jvm = ["-Djava.library.path=${natives_directory}", "-cp", "${classpath}"]
        game = vjson.get("minecraftArguments", "").split()
    jvm = [a for a in jvm if not a.startswith("-Dminecraft.launcher.")]
    if "${classpath}" not in " ".join(jvm):
        jvm += ["-cp", "${classpath}"]
    pre = ["-Xmx%dM" % ram_mb, "-Xms%dM" % min(512, ram_mb),
           "-Dminecraft.launcher.brand=" + LAUNCHER_NAME,
           "-Dminecraft.launcher.version=" + LAUNCHER_VERSION,
           "-Dfile.encoding=UTF-8"]
    if java < 8:
        pre.append("-XX:MaxPermSize=256m")  # Java 7
    if agent:
        pre.append(agent)
    pre += (extra_jvm or [])
    cmd = pre + [subst(a, values) for a in jvm] + [vjson["mainClass"]] + \
        [subst(a, values) for a in game]
    return cmd


def required_java_major(vjson):
    jv = vjson.get("javaVersion")
    if jv and "majorVersion" in jv:
        return int(jv["majorVersion"])
    return 8


def launch(paths, settings, version_id, report):
    """
    Главная функция: скачать всё нужное и запустить игру.
    Возвращает subprocess.Popen. settings - словарь настроек.
    """
    paths.ensure()
    manifest = None
    try:
        manifest = fetch_manifest(paths)
    except Exception as e:
        report("log", "Нет связи с Mojang (%s) - работаю с тем, что скачано" % e)
    vjson = load_version_json(paths, version_id, manifest, report)

    # --- Java ---
    report("status", "Ищу Java...")
    need = required_java_major(vjson)
    if settings.get("java"):
        j = probe_java(settings["java"])
        if not j:
            raise IOError("Указанная Java не запускается: " + settings["java"])
        warn = None
    else:
        j, warn = choose_java(list_javas(paths), need)
    if j is None:
        raise IOError((warn or "Java не найдена") +
                      ". Положите нужную Java в папку data\\runtime\\<имя>\\bin\\java.exe "
                      "или установите её.")
    if warn:
        report("log", "! " + warn)
    report("log", "Java: %r (нужна %d)" % (j, need))
    is64 = j.is64

    # --- клиент ---
    jar_id = vjson["_jar_id"]
    jar_path = os.path.join(paths.versions, jar_id, jar_id + ".jar")
    cl = (vjson.get("downloads") or {}).get("client")
    if cl:
        download_many(paths, [(cl["url"], jar_path, cl.get("sha1"), cl.get("size"))],
                      report, "Клиент игры")
    elif not os.path.isfile(jar_path):
        raise IOError("Нет клиента " + jar_path)

    # --- библиотеки ---
    cp_tasks, native_tasks, cp = resolve_libraries(paths, vjson, is64)
    download_many(paths, cp_tasks + [t for t, _ in native_tasks], report, "Библиотеки")
    natives_dir = os.path.join(paths.versions, version_id, "natives")
    extract_natives(native_tasks, natives_dir)
    cp.append(jar_path)

    # --- ресурсы ---
    assets_index, assets_root, idx = prepare_assets(paths, vjson, report)
    game_dir = paths.mc
    game_assets = assets_root
    if idx is not None and (idx.get("virtual") or idx.get("map_to_resources")):
        if idx.get("map_to_resources"):
            game_assets = os.path.join(game_dir, "resources")
        else:
            game_assets = os.path.join(paths.assets, "virtual", "legacy")
        report("status", "Копирую ресурсы для старой версии...")
        copy_virtual_assets(paths, idx, game_assets)

    # --- аккаунт ---
    agent = None
    if settings.get("mode") == "ely":
        acc = ely_ensure_valid(paths, settings.get("ely"))
        settings["ely"] = acc
        name, uid, token, utype = acc["username"], acc["uuid"], acc["accessToken"], "mojang"
        if j.major >= 8:
            try:
                inj = ensure_injector(paths, report)
                agent = "-javaagent:%s=ely.by" % inj
            except Exception as e:
                report("log", "! authlib-injector не скачан (%s): скины Ely.by могут не работать" % e)
        else:
            report("log", "! Java 7 не поддерживает authlib-injector - скины Ely.by только в старых версиях")
    else:
        name = settings.get("username") or "Player"
        uid, token, utype = offline_uuid(name), "0", "legacy"

    sep = ";" if IS_WIN else ":"
    values = {
        "auth_player_name": name, "version_name": version_id,
        "game_directory": game_dir, "assets_root": assets_root,
        "assets_index_name": assets_index, "auth_uuid": uid,
        "auth_access_token": token, "auth_session": "token:%s:%s" % (token, uid),
        "user_type": utype, "version_type": vjson.get("type", "release"),
        "user_properties": "{}", "game_assets": game_assets,
        "natives_directory": natives_dir, "launcher_name": LAUNCHER_NAME,
        "launcher_version": LAUNCHER_VERSION, "classpath": sep.join(cp),
        "classpath_separator": sep, "library_directory": paths.libraries,
        "clientid": "", "auth_xuid": "",
    }
    extra = settings.get("jvm_args", "").split()
    cmd = [j.path] + build_command(vjson, j.major, is64, values,
                                   int(settings.get("ram", 1024)), extra, agent)
    report("status", "Запускаю игру...")
    kw = {}
    if IS_WIN:
        kw["creationflags"] = CREATE_NO_WINDOW
    return subprocess.Popen(cmd, cwd=game_dir, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, **kw)


# --------------------------------------------------------------------------
# Настройки
# --------------------------------------------------------------------------
DEFAULTS = {"mode": "offline", "username": "Player", "ely": None, "ram": 1024,
            "java": "", "jvm_args": "", "theme": "Windows XP (Luna)",
            "show_snapshots": False, "last_version": ""}


def load_settings(paths):
    s = dict(DEFAULTS)
    try:
        with open(paths.settings, "rb") as f:
            s.update(json.loads(f.read().decode("utf-8")))
    except Exception:
        pass
    return s


def save_settings(paths, s):
    paths.ensure()
    with open(paths.settings, "wb") as f:
        f.write(json.dumps(s, indent=2, ensure_ascii=False).encode("utf-8"))


def default_ram_mb():
    """Разумное значение по умолчанию: 1024 на 32-bit/малой памяти."""
    return 1024
