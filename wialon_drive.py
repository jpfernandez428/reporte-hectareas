"""Datos de Wialon a Google Drive, una vez al dia (SOLO LECTURA de Wialon).

Por cada maquina de config.json baja los mensajes del dia (hora de Chile) y
deja dos archivos CSV:
  - wialon_resumen_AAAA-MM-DD.csv: una fila por maquina con las horas de
    motor propias (llave dada Y voltaje de carga), los minutos con llave dada, en movimiento, con llave y sin movimiento, el voltaje (minimo,
    maximo y promedio, con y sin llave) y los parametros que manda el equipo.
  - wialon_minutos_AAAA-MM-DD.csv: la serie por minuto (llave, motor, velocidad,
    movimiento, voltaje) de cada maquina.

Los sube a la carpeta "Wialon diario CYH" del Drive del usuario a traves de
una aplicacion web de Apps Script (drive/subir_a_drive.gs), con los secrets
DRIVE_WEBAPP_URL y DRIVE_CLAVE. Sin esos secrets, los archivos quedan solo
como artefacto de la corrida en GitHub (30 dias).

No toca la corrida diaria ni escribe en el repositorio. El token de Wialon
viene solo del secret WIALON_TOKEN; nunca se imprime.

Uso: python3 wialon_drive.py
  FECHA_INICIO / FECHA_FIN (AAAA-MM-DD): rango de dias; vacio = ayer.
"""
import csv
import io
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

ZONA = ZoneInfo("America/Santiago")
CARPETA = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(CARPETA, "config.json"), encoding="utf-8") as f:
    CONFIG = json.load(f)
WIALON_HOST = CONFIG.get("host", "https://hst-api.wialon.com")
CARPETA_SALIDA = os.path.join(CARPETA, "salida_wialon_drive")

# Igual que horas_motor de reporte_correo.py: un intervalo de mas de 15 min
# entre dos mensajes no se cuenta (el equipo con la llave cortada casi no
# manda datos).
INTERVALO_MAXIMO_S = 900
VELOCIDAD_MOVIMIENTO_KMH = 1.0   # mismo umbral de "en movimiento" del tablero
PARAMETRO_LLAVE_DEFECTO = "io_239"
PARAMETROS_VOLTAJE = ("pwr_ext", "io_66")   # voltaje externo (bateria/alternador)
PARAMETRO_MOVIMIENTO = "io_240"
TAMANO_MAXIMO_ARCHIVO = 8_000_000        # bytes por archivo enviado a Drive
RUTA_GEOCERCAS = os.path.join(CARPETA, "docs", "datos", "geocercas.json")


def cargar_geocercas():
    """Contornos de las geocercas (cuarteles) que deja la corrida de la noche
    en docs/datos/geocercas.json. Solo se leen; no se pide nada nuevo a Wialon."""
    try:
        with open(RUTA_GEOCERCAS, encoding="utf-8") as f:
            datos = json.load(f)
    except (OSError, ValueError):
        print("GEOCERCAS | no se pudo leer docs/datos/geocercas.json; el archivo sale sin geocerca")
        return []
    geocercas = []
    for nombre, g in datos.items():
        contorno = g.get("contorno") or []
        if len(contorno) < 3:
            continue
        xs, ys = [p[0] for p in contorno], [p[1] for p in contorno]
        geocercas.append({"nombre": nombre, "area_ha": g.get("area_ha") or 0, "contorno": contorno,
                          "caja": (min(xs), max(xs), min(ys), max(ys))})
    # La mas chica primero: si una geocerca esta dentro de otra (ej. un cuartel
    # dentro de un campo completo), gana la del cuartel.
    geocercas.sort(key=lambda g: g["area_ha"])
    print(f"GEOCERCAS | {len(geocercas)} geocercas cargadas")
    return geocercas


def dentro(lon, lat, contorno):
    """Punto dentro del poligono (regla del rayo)."""
    adentro = False
    j = len(contorno) - 1
    for i in range(len(contorno)):
        xi, yi = contorno[i]
        xj, yj = contorno[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            adentro = not adentro
        j = i
    return adentro


def geocerca_de(lon, lat, geocercas, cache):
    clave = (round(lon, 4), round(lat, 4))   # ~10 m: mismo punto, misma respuesta
    if clave not in cache:
        cache[clave] = ""
        for g in geocercas:
            x0, x1, y0, y1 = g["caja"]
            if x0 <= lon <= x1 and y0 <= lat <= y1 and dentro(lon, lat, g["contorno"]):
                cache[clave] = g["nombre"]
                break
    return cache[clave]


def posicion(mensaje):
    pos = mensaje.get("pos") or {}
    lon, lat = pos.get("x"), pos.get("y")
    if lon is None or lat is None or (lon == 0 and lat == 0):
        return None
    return float(lon), float(lat)


def geocercas_con_motor(filas):
    """Minutos con motor por geocerca, de mayor a menor: 'Cuartel A (320); Cuartel B (40)'."""
    cuenta = {}
    for f in filas:
        if f.get("motor") == 1:
            g = f.get("geocerca") or "fuera de geocerca"
            cuenta[g] = cuenta.get(g, 0) + 1
    orden = sorted(cuenta.items(), key=lambda kv: -kv[1])
    return orden

# Contador propio de horas de motor (regla del usuario, 17-12-2026): el motor
# cuenta como encendido solo si hay llave dada Y el voltaje muestra que el
# alternador esta cargando. Llave dada sin subida de voltaje = motor apagado.
# Umbral inicial (a calibrar con el Tractor 10 del 15 y 16-12): 13,2 V en
# equipos de 12 V; en equipos de 24 V (voltaje en reposo sobre 20 V), 26,4 V.
UMBRAL_MOTOR_12V = float(os.environ.get("UMBRAL_MOTOR_12V", "13.2"))
UMBRAL_MOTOR_24V = float(os.environ.get("UMBRAL_MOTOR_24V", "26.4"))


def wialon(sid, svc, params, intentos=4):
    """Llamada de solo lectura a Wialon, con reintentos."""
    for k in range(intentos):
        try:
            r = requests.get(f"{WIALON_HOST}/wialon/ajax.html",
                             params={"svc": svc, "params": json.dumps(params), "sid": sid}, timeout=120)
            data = r.json()
            if not (isinstance(data, dict) and data.get("error")):
                return data
        except (requests.RequestException, ValueError):
            pass
        time.sleep(10 * (k + 1))
    raise RuntimeError(f"Wialon no respondio a {svc}")


def login():
    token = os.environ.get("WIALON_TOKEN", "").strip()
    if not token:
        sys.exit("Falta el secret WIALON_TOKEN.")
    r = requests.get(f"{WIALON_HOST}/wialon/ajax.html",
                     params={"svc": "token/login", "params": json.dumps({"token": token})}, timeout=30)
    data = r.json()
    if "eid" not in data:
        sys.exit(f"Error al conectar con Wialon (codigo {data.get('error')}).")
    return data["eid"]


def ficha_unidad(sid, unit_id):
    """Sensores y contador de horas de motor (cneh) de la unidad."""
    return wialon(sid, "core/search_item", {"id": unit_id, "flags": 0x1 | 0x400 | 0x1000 | 0x2000}).get("item", {})


def mensajes_dia(sid, unit_id, dia):
    inicio = datetime(dia.year, dia.month, dia.day, tzinfo=ZONA).timestamp()
    siguiente = dia + timedelta(days=1)
    fin = datetime(siguiente.year, siguiente.month, siguiente.day, tzinfo=ZONA).timestamp()
    data = wialon(sid, "messages/load_interval", {"itemId": unit_id, "timeFrom": int(inicio),
                                                  "timeTo": int(fin) - 1, "flags": 0,
                                                  "flagsMask": 0, "loadCount": 0xFFFFFFFF})
    return sorted((m for m in data.get("messages", []) if m.get("t")), key=lambda m: m["t"])


def valor_parametro(mensaje, parametro):
    """Valor de un parametro simple ("io_239", "in1", ...); None si no viene."""
    m = re.fullmatch(r"in(\d+)", parametro or "")
    if m:
        return (mensaje.get("i") or 0) >> (int(m.group(1)) - 1) & 1
    if not re.fullmatch(r"[A-Za-z_][\w]*", parametro or ""):
        return None
    return (mensaje.get("p") or {}).get(parametro)


def parametro_llave(ficha):
    for s in (ficha.get("sens") or {}).values():
        if s.get("t") in ("engine operation", "ignition") and re.fullmatch(r"[A-Za-z_][\w]*", s.get("p") or ""):
            return s["p"]
    return PARAMETRO_LLAVE_DEFECTO


def parametro_voltaje(mensajes):
    """El primer parametro de voltaje externo que de verdad trae el equipo."""
    for p in PARAMETROS_VOLTAJE:
        if any(p in (m.get("p") or {}) for m in mensajes):
            return p
    return None


def voltaje(mensaje, parametro):
    v = valor_parametro(mensaje, parametro) if parametro else None
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return round(v / 1000 if v > 100 else v, 2)   # io_66 viene en milivolts


def velocidad(mensaje):
    return float((mensaje.get("pos") or {}).get("s") or 0)


def llave(mensaje, parametro):
    v = valor_parametro(mensaje, parametro)
    if v is None:
        return None
    try:
        return 1 if float(v) > 0 else 0
    except (TypeError, ValueError):
        return None


def hora_local(t):
    return datetime.fromtimestamp(t, ZONA)


def umbral_motor(mensajes, p_volt):
    """Umbral de voltaje de motor encendido segun el sistema del equipo (12 o
    24 V), mirando el voltaje mas bajo del dia. None si no hay voltaje."""
    volts = [v for m in mensajes if (v := voltaje(m, p_volt)) is not None and v > 5]
    if not volts:
        return None
    return UMBRAL_MOTOR_24V if min(volts) > 20 else UMBRAL_MOTOR_12V


def motor(mensaje, p_llave, p_volt, umbral):
    """1 = llave dada y voltaje de carga; 0 = no; None = no se puede saber."""
    k = llave(mensaje, p_llave)
    if k is None:
        return None
    if not k:
        return 0
    v = voltaje(mensaje, p_volt)
    if umbral is None or v is None:
        return None
    return 1 if v >= umbral else 0


def resumir(mensajes, p_llave, p_volt):
    """Minutos con llave / con motor / en movimiento (cada intervalo entre dos
    mensajes se le asigna al estado del primero) y voltajes."""
    seg = {"llave": 0.0, "mov": 0.0, "llave_sin_mov": 0.0, "mov_sin_llave": 0.0,
           "motor": 0.0, "llave_motor_apagado": 0.0, "llave_sin_voltaje": 0.0}
    umbral = umbral_motor(mensajes, p_volt)
    for a, b in zip(mensajes, mensajes[1:]):
        dt = b["t"] - a["t"]
        if not 0 < dt <= INTERVALO_MAXIMO_S:
            continue
        k = llave(a, p_llave)
        mov = velocidad(a) >= VELOCIDAD_MOVIMIENTO_KMH
        mo = motor(a, p_llave, p_volt, umbral)
        if k:
            seg["llave"] += dt
            if mo == 1:
                seg["motor"] += dt
            elif mo == 0:
                seg["llave_motor_apagado"] += dt
            else:
                seg["llave_sin_voltaje"] += dt
            if not mov:
                seg["llave_sin_mov"] += dt
        if mov:
            seg["mov"] += dt
            if k == 0:
                seg["mov_sin_llave"] += dt
    con_llave = [v for m in mensajes if llave(m, p_llave) and (v := voltaje(m, p_volt)) is not None]
    sin_llave = [v for m in mensajes if llave(m, p_llave) == 0 and (v := voltaje(m, p_volt)) is not None]

    def est(lista):
        if not lista:
            return "", "", ""
        return min(lista), max(lista), round(sum(lista) / len(lista), 2)

    return {k: round(v / 60, 1) for k, v in seg.items()}, est(con_llave), est(sin_llave), umbral


def serie_por_minuto(mensajes, p_llave, p_volt, geocercas=(), cache=None):
    """Una fila por minuto con mensajes: llave (1 si estuvo dada en algun
    mensaje), velocidad maxima, movimiento del equipo (io_240), voltaje
    promedio, y la ultima posicion GPS del minuto con su geocerca."""
    cache = {} if cache is None else cache
    umbral = umbral_motor(mensajes, p_volt)
    minutos = {}
    for m in mensajes:
        clave = hora_local(m["t"]).strftime("%H:%M")
        minutos.setdefault(clave, []).append(m)
    filas = []
    for hhmm in sorted(minutos):
        grupo = minutos[hhmm]
        llaves = [x for x in (llave(m, p_llave) for m in grupo) if x is not None]
        volts = [v for v in (voltaje(m, p_volt) for m in grupo) if v is not None]
        movs = [valor_parametro(m, PARAMETRO_MOVIMIENTO) for m in grupo]
        movs = [x for x in movs if x is not None]
        motores = [x for x in (motor(m, p_llave, p_volt, umbral) for m in grupo) if x is not None]
        puntos = [p for p in (posicion(m) for m in grupo) if p is not None]
        lon, lat = puntos[-1] if puntos else (None, None)
        filas.append({
            "latitud": round(lat, 6) if puntos else "",
            "longitud": round(lon, 6) if puntos else "",
            "geocerca": geocerca_de(lon, lat, geocercas, cache) if puntos else "",
            "hora": hhmm,
            "llave": max(llaves) if llaves else "",
            "motor": max(motores) if motores else "",
            "velocidad_kmh": round(max(velocidad(m) for m in grupo), 1),
            "movimiento_equipo": max(movs) if movs else "",
            "voltaje": round(sum(volts) / len(volts), 2) if volts else "",
            "mensajes": len(grupo),
        })
    return filas


COLUMNAS_RESUMEN = ["fecha", "maquina", "labor", "id_wialon", "mensajes", "primer_mensaje", "ultimo_mensaje",
                    "parametro_llave", "horas_motor_propias", "min_motor", "min_llave",
                    "min_llave_motor_apagado", "min_llave_sin_voltaje", "umbral_voltaje_motor",
                    "min_movimiento", "min_llave_sin_movimiento",
                    "min_movimiento_sin_llave", "parametro_voltaje",
                    "volt_min_llave", "volt_max_llave", "volt_prom_llave",
                    "volt_min_sin_llave", "volt_max_sin_llave", "volt_prom_sin_llave",
                    "horometro_wialon_h", "geocerca_principal", "geocercas_con_motor",
                    "parametros_del_equipo", "error"]
COLUMNAS_MINUTOS = ["fecha", "maquina", "hora", "llave", "motor", "velocidad_kmh", "movimiento_equipo", "voltaje",
                    "latitud", "longitud", "geocerca", "mensajes"]


def a_csv(columnas, filas):
    salida = io.StringIO()
    w = csv.DictWriter(salida, fieldnames=columnas, extrasaction="ignore")
    w.writeheader()
    w.writerows(filas)
    return salida.getvalue()


def partes(texto):
    """Corta un CSV grande en partes de menos de TAMANO_MAXIMO_ARCHIVO, cada
    una con su encabezado."""
    if len(texto.encode("utf-8")) <= TAMANO_MAXIMO_ARCHIVO:
        return [texto]
    lineas = texto.splitlines(keepends=True)
    encabezado, resto = lineas[0], lineas[1:]
    salida, actual, tam = [], [encabezado], len(encabezado.encode("utf-8"))
    for linea in resto:
        n = len(linea.encode("utf-8"))
        if tam + n > TAMANO_MAXIMO_ARCHIVO and len(actual) > 1:
            salida.append("".join(actual))
            actual, tam = [encabezado], len(encabezado.encode("utf-8"))
        actual.append(linea)
        tam += n
    salida.append("".join(actual))
    return salida


def subir_a_drive(nombre, contenido):
    """Envia el archivo a la aplicacion web de Apps Script. False si no hay
    Drive configurado o fallo (el archivo queda igual como artefacto)."""
    url = os.environ.get("DRIVE_WEBAPP_URL", "").strip()
    clave = os.environ.get("DRIVE_CLAVE", "").strip()
    if not url or not clave:
        return False
    cuerpo = json.dumps({"clave": clave, "nombre": nombre, "contenido": contenido})
    for k in range(3):
        try:
            # Apps Script responde con una redireccion; requests la sigue con GET
            # y ahi viene la respuesta del script.
            r = requests.post(url, data=cuerpo.encode("utf-8"),
                              headers={"Content-Type": "text/plain; charset=utf-8"}, timeout=180)
            data = r.json()
            if data.get("ok"):
                return True
            print(f"DRIVE | {nombre}: el script respondio {data.get('error')}")
            if data.get("error") in ("clave", "nombre"):
                return False
        except (requests.RequestException, ValueError) as e:
            print(f"DRIVE | {nombre}: intento {k + 1} fallo ({type(e).__name__})")
        time.sleep(15 * (k + 1))
    return False


def dias_a_exportar():
    hoy = datetime.now(ZONA).date()
    ayer = hoy - timedelta(days=1)
    ini = os.environ.get("FECHA_INICIO", "").strip()
    fin = os.environ.get("FECHA_FIN", "").strip()
    desde = date.fromisoformat(ini) if ini else (date.fromisoformat(fin) if fin else ayer)
    hasta = date.fromisoformat(fin) if fin else (desde if ini else ayer)
    if hasta < desde:
        desde, hasta = hasta, desde
    hasta = min(hasta, hoy)
    return [desde + timedelta(days=k) for k in range((hasta - desde).days + 1)]


def imprimir_calibracion(fecha, nombre, msgs, p_llave, p_volt):
    """Para calibrar el umbral: minutos con llave dada por cada 0,1 V, y los
    cambios de llave con el voltaje de antes y despues (solo en el registro)."""
    por_volt = {}
    for a, b in zip(msgs, msgs[1:]):
        dt = b["t"] - a["t"]
        if 0 < dt <= INTERVALO_MAXIMO_S and llave(a, p_llave):
            v = voltaje(a, p_volt)
            clave = f"{v:.1f}" if v is not None else "sin dato"
            por_volt[clave] = por_volt.get(clave, 0) + dt / 60
    for clave in sorted(por_volt):
        print(f"CALIBRACION | {fecha} | {nombre} | {clave} V | {por_volt[clave]:.1f} min con llave")
    anterior = None
    for i, m in enumerate(msgs):
        k = llave(m, p_llave)
        if anterior is not None and k != anterior:
            tramo = msgs[max(0, i - 3):i + 6]
            serie = " ".join(f"{hora_local(x['t']).strftime('%H:%M:%S')}={voltaje(x, p_volt)}V/{llave(x, p_llave)}"
                             for x in tramo)
            print(f"CAMBIO LLAVE | {fecha} | {nombre} | {anterior}->{k} | {serie}")
        anterior = k


def exportar_dia(sid, dia, fichas, geocercas=(), cache=None):
    resumen, minutos = [], []
    cache = {} if cache is None else cache
    fecha = dia.isoformat()
    for u in CONFIG["unidades"]:
        fila = {"fecha": fecha, "maquina": u["nombre"], "labor": u.get("labor", ""), "id_wialon": u["id"]}
        try:
            ficha = fichas.get(u["id"]) or {}
            msgs = mensajes_dia(sid, u["id"], dia)
            p_llave = parametro_llave(ficha)
            p_volt = parametro_voltaje(msgs)
            seg, con_llave, sin_llave, umbral = resumir(msgs, p_llave, p_volt)
            parametros = sorted({p for m in msgs for p in (m.get("p") or {})})
            fila.update({
                "mensajes": len(msgs),
                "primer_mensaje": hora_local(msgs[0]["t"]).strftime("%H:%M:%S") if msgs else "",
                "ultimo_mensaje": hora_local(msgs[-1]["t"]).strftime("%H:%M:%S") if msgs else "",
                "parametro_llave": p_llave,
                "horas_motor_propias": round(seg["motor"] / 60, 2),
                "min_motor": seg["motor"], "min_llave": seg["llave"],
                "min_llave_motor_apagado": seg["llave_motor_apagado"],
                "min_llave_sin_voltaje": seg["llave_sin_voltaje"],
                "umbral_voltaje_motor": umbral if umbral is not None else "",
                "min_movimiento": seg["mov"],
                "min_llave_sin_movimiento": seg["llave_sin_mov"], "min_movimiento_sin_llave": seg["mov_sin_llave"],
                "parametro_voltaje": p_volt or "",
                "volt_min_llave": con_llave[0], "volt_max_llave": con_llave[1], "volt_prom_llave": con_llave[2],
                "volt_min_sin_llave": sin_llave[0], "volt_max_sin_llave": sin_llave[1],
                "volt_prom_sin_llave": sin_llave[2],
                "horometro_wialon_h": round(ficha["cneh"], 1) if ficha.get("cneh") is not None else "",
                "parametros_del_equipo": " ".join(parametros),
            })
            serie = serie_por_minuto(msgs, p_llave, p_volt, geocercas, cache)
            for f in serie:
                minutos.append({"fecha": fecha, "maquina": u["nombre"], **f})
            con_motor = geocercas_con_motor(serie)
            fila["geocerca_principal"] = con_motor[0][0] if con_motor else ""
            fila["geocercas_con_motor"] = "; ".join(f"{g} ({n})" for g, n in con_motor)
            print(f"{fecha} | {u['nombre']}: {len(msgs)} mensajes, motor {seg['motor']} min, "
                  f"llave {seg['llave']} min, llave con motor apagado {seg['llave_motor_apagado']} min, "
                  f"sin voltaje {seg['llave_sin_voltaje']} min, movimiento {seg['mov']} min, "
                  f"voltaje {p_volt or '-'} con llave {con_llave} sin llave {sin_llave}, umbral {umbral}, "
                  f"geocerca {fila['geocerca_principal'] or '-'}")
            prueba = os.environ.get("PRUEBA_MAQUINA", "").strip().lower()
            if prueba and prueba in u["nombre"].lower():
                imprimir_calibracion(fecha, u["nombre"], msgs, p_llave, p_volt)
        except Exception as e:   # una maquina con problemas no bota el dia
            fila["error"] = type(e).__name__
            print(f"{fecha} | {u['nombre']}: ERROR {type(e).__name__}")
        resumen.append(fila)
    return resumen, minutos


def main():
    sid = login()
    os.makedirs(CARPETA_SALIDA, exist_ok=True)
    # Ficha de cada unidad una sola vez (sensores y contador de horas de motor).
    # Ojo: el horometro es el valor de Wialon al momento de la corrida.
    fichas = {}
    for u in CONFIG["unidades"]:
        try:
            fichas[u["id"]] = ficha_unidad(sid, u["id"])
        except RuntimeError:
            fichas[u["id"]] = {}
    geocercas = cargar_geocercas()
    cache = {}
    fallas = 0
    for dia in dias_a_exportar():
        resumen, minutos = exportar_dia(sid, dia, fichas, geocercas, cache)
        archivos = [(f"wialon_resumen_{dia.isoformat()}.csv", a_csv(COLUMNAS_RESUMEN, resumen))]
        trozos = partes(a_csv(COLUMNAS_MINUTOS, minutos))
        for k, trozo in enumerate(trozos, 1):
            sufijo = "" if len(trozos) == 1 else f"_parte{k}"
            archivos.append((f"wialon_minutos_{dia.isoformat()}{sufijo}.csv", trozo))
        for nombre, contenido in archivos:
            with open(os.path.join(CARPETA_SALIDA, nombre), "w", encoding="utf-8", newline="") as f:
                f.write(contenido)
            if os.environ.get("DRIVE_WEBAPP_URL") and os.environ.get("DRIVE_CLAVE"):
                ok = subir_a_drive(nombre, contenido)
                print(f"DRIVE | {nombre}: {'guardado' if ok else 'NO se pudo guardar'}")
                fallas += 0 if ok else 1
            else:
                print(f"DRIVE | {nombre}: sin Drive configurado, queda solo como artefacto")
    if fallas:
        sys.exit(f"{fallas} archivo(s) no se pudieron guardar en Drive.")


if __name__ == "__main__":
    main()
