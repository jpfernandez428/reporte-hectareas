"""Prueba (solo lectura de Wialon) del arreglo de posiciones falsas del GPS.
Corre en la rama prueba-gps-dudoso; no guarda nada en el repositorio."""
import os, sys, json
from datetime import date, datetime
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import reporte_hectareas as rh

sid = rh.wialon_login(os.environ["WIALON_TOKEN"])
por_nombre = {u["nombre"]: u for u in rh.UNIDADES}
def unidad(prefijo):
    return next(u for n, u in por_nombre.items() if n.startswith(prefijo))
def hora(t):
    return datetime.fromtimestamp(t, rh.ZONA_HORARIA).strftime("%d-%m %H:%M")

print("=== 1. Dias completos (messages/load_interval) ===")
for prefijo, dia, nota in [("Tractor 13 ", date(2026, 12, 21), "reinicio del GPS"),
                           ("Tractor 10 ", date(2026, 12, 18), "traslado en camion"),
                           ("Tractor 7 ", date(2026, 12, 22), "trabajo normal")]:
    u = unidad(prefijo)
    ini = rh.inicio_dia_chile(dia)
    params = json.dumps({"itemId": u["id"], "timeFrom": int(ini), "timeTo": int(ini + 86400),
                         "flags": 0, "flagsMask": 0, "loadCount": 0xFFFFFFFF})
    ms = rh.requests.get(f"{rh.WIALON_HOST}/wialon/ajax.html",
                         params={"svc": "messages/load_interval", "params": params, "sid": sid}, timeout=60).json()
    ms = sorted((m for m in ms.get("messages", []) if m.get("pos")), key=lambda m: m["t"])
    f = rh.marcar_posiciones_falsas(ms)
    falsas = [hora(m["t"]) for m, x in zip(ms, f) if x]
    km = sum(rh.distancia_m((a["pos"]["x"], a["pos"]["y"]), (b["pos"]["x"], b["pos"]["y"])) for a, b in zip(ms, ms[1:])) / 1000
    print(f"{u['nombre']} {dia} ({nota}): {len(ms)} mensajes, {km:.1f} km, falsas {len(falsas)}"
          + (f" (de {falsas[0]} a {falsas[-1]})" if falsas else ""))

print("=== 2. Toda la flota: ultimos 200 mensajes (messages/load_last) ===")
ultimos = rh.ultimos_mensajes(sid)
revisadas, marcadas, errores = 0, [], []
import time
for u in rh.UNIDADES:
    t, lon, lat, _ = ultimos.get(u["id"], (None, None, None, None))
    if not t or time.time() - t > rh.DIAS_FLOTA * 86400 or lon is None:
        continue
    try:
        ms = rh.ultimos_mensajes_unidad(sid, u["id"], t)
        revisadas += 1
        a = rh.revisar_posicion(ms)
        if a:
            marcadas.append((u["nombre"], len(ms), a))
    except Exception as e:
        errores.append((u["nombre"], str(e)[:200]))
print(f"Maquinas revisadas: {revisadas} | con GPS dudoso: {len(marcadas)} | errores de lectura: {len(errores)}")
for n, k, a in marcadas:
    print(f"  DUDOSO {n} ({k} mensajes): desde {a['desde']}, falsa {a['lat_falsa']},{a['lon_falsa']} -> buena {a['lat']},{a['lon']}")
for n, e in errores:
    print(f"  ERROR {n}: {e}")
