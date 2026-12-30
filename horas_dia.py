"""
horas_dia.py

Horas de motor de cada maquina, dia por dia, guardadas PARA SIEMPRE en
docs/datos/horas_dia.json (arreglo de los dias sin contar, dic-2026).

Por que: el tablero de la flota (flota.json) guarda solo 30 dias y sus horas
cuentan solo el tiempo a 1 km/h o mas. Picando, los tractores avanzan cerca de
0,6 km/h: el dia quedaba con menos de 1 hora y no se le contaba al operador.

Dia trabajado segun el motor (regla del usuario): la maquina trabajo en el campo.
  - Motor encendido = llave dada Y voltaje de carga (igual que wialon_drive.py;
    si el equipo no manda voltaje, solo la llave).
  - Solo cuenta el motor DENTRO DEL CAMPO: no en la central (CYH y sus
    alrededores), ni en un taller externo (config.json -> talleres_externos),
    ni a velocidad de camino (traslado).
  - Al menos HORAS_DIA_TRABAJADO (1 h) y al menos 2 pasadas paralelas, una al
    lado de la otra. NO depende de geocercas.
  - Con 1 h o mas de motor pero sin pasadas paralelas: "dudoso" (no se cuenta
    solo; se muestra para que el usuario lo confirme).

No calcula ni cambia hectareas. Wialon es SOLO LECTURA.

Uso:
  python3 horas_dia.py            los dias que falten hasta ayer (corrida de la noche)
  FECHA_INICIO_MANUAL / FECHA_FIN_MANUAL (AAAA-MM-DD): rango a completar.
"""

import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import reporte_hectareas as rh
import wialon_drive as wd

RUTA = os.path.join(rh.CARPETA_DATOS, "horas_dia.json")
HORAS_DIA_TRABAJADO = 1.0
LINEAS_MINIMAS = 2             # hileras paralelas (regla del usuario)
# De esa hora de motor, al menos media trabajando en las pasadas: dar vueltas por los
# caminos del campo o el motor andando detenido no alcanza.
HORAS_MINIMAS_EN_PASADAS = 0.5
DIAS_REPASO = 7                # se rehacen los ultimos dias: hay GPS que manda sus datos tarde
DESCARGAS_A_LA_VEZ = 4
PUNTOS = []
HUECO_MAXIMO_S = 900           # entre dos mensajes; mas que esto no cuenta (igual que wialon_drive.py)
# Para reconocer pasadas con la maquina a cualquier velocidad de trabajo.
PASO_MINIMO_M = 8              # un punto cada 8 m o mas (quita el temblor del GPS detenido)
SALTO_MAXIMO_M = 200
LARGO_MINIMO_PASADA_M = 25
GIRO_MAXIMO_GRADOS = 25
MISMO_RUMBO_GRADOS = 12
SEPARACION_MINIMA_M = 3        # menos que esto es la misma huella
SEPARACION_MAXIMA_M = 80       # las pasadas van una al lado de la otra


def cargar():
    if os.path.exists(RUTA):
        with open(RUTA, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"dias": {}}


def guardar(datos):
    datos["actualizado"] = datetime.now(rh.ZONA_HORARIA).strftime("%d-%m-%Y %H:%M")
    temporal = RUTA + ".tmp"
    with open(temporal, "w", encoding="utf-8") as f:
        # Un dia por linea: el archivo crece poco a poco y se puede comparar.
        dias = ",\n".join(f"  {json.dumps(d)}: {json.dumps(m, ensure_ascii=False, sort_keys=True)}"
                          for d, m in sorted(datos["dias"].items()))
        f.write('{\n "actualizado": %s,\n "dias": {\n%s\n }\n}\n' % (json.dumps(datos["actualizado"]), dias))
    os.replace(temporal, RUTA)


def diferencia_rumbo(a, b, vuelta=360):
    d = abs(a - b) % vuelta
    return min(d, vuelta - d)


def pasadas(puntos):
    """Tramos rectos de la maquina: [((x, y) inicio, (x, y) fin, rumbo, hora inicio, hora fin)].
    puntos: [(t, x, y)] en orden de hora."""
    finos = []
    for p in puntos:
        if not finos or math.hypot(p[1] - finos[-1][1], p[2] - finos[-1][2]) >= PASO_MINIMO_M:
            finos.append(p)
    salida, actual = [], []

    def cerrar():
        if len(actual) >= 2:
            (t0, x0, y0), (t1, x1, y1) = actual[0], actual[-1]
            if math.hypot(x1 - x0, y1 - y0) >= LARGO_MINIMO_PASADA_M:
                salida.append(((x0, y0), (x1, y1), math.degrees(math.atan2(y1 - y0, x1 - x0)) % 360, t0, t1))

    for p in finos:
        if actual:
            a = actual[-1]
            salto = math.hypot(p[1] - a[1], p[2] - a[2])
            rumbo = math.degrees(math.atan2(p[2] - a[2], p[1] - a[1])) % 360
            if len(actual) >= 2:
                i = actual[0]
                general = math.degrees(math.atan2(a[2] - i[2], a[1] - i[1])) % 360
            else:
                general = rumbo
            if salto > SALTO_MAXIMO_M or p[0] - a[0] > HUECO_MAXIMO_S * 2:
                cerrar()
                actual = []
            elif diferencia_rumbo(rumbo, general) > GIRO_MAXIMO_GRADOS:
                cerrar()
                actual = [a]
        actual.append(p)
    cerrar()
    return salida


def trabajo_en_pasadas(puntos):
    """(lineas, horas): cuantas pasadas paralelas distintas hizo la maquina, una al
    lado de la otra, y cuanto tiempo estuvo en ellas (con los giros). Ir y volver por
    el mismo camino, dar vueltas al campo o cruzarlo no suma. puntos: [(t, x, y)]."""
    ps = []
    for (x0, y0), (x1, y1), rumbo, t0, t1 in pasadas(puntos):
        ps.append({"p": ((x0, y0), (x1, y1)), "rumbo": rumbo, "t0": t0, "t1": t1, "serie": False})
    lineas = 0
    for i, q in enumerate(ps):
        r = math.radians(q["rumbo"])
        ux, uy = math.cos(r), math.sin(r)

        def medir(o):
            (x0, y0), (x1, y1) = o["p"]
            a, b = sorted((x0 * ux + y0 * uy, x1 * ux + y1 * uy))
            return (y0 * ux - x0 * uy + y1 * ux - x1 * uy) / 2, a, b

        lado, a, b = medir(q)
        vecinas = []
        for j, o in enumerate(ps):
            if j == i or diferencia_rumbo(q["rumbo"], o["rumbo"], 180) > MISMO_RUMBO_GRADOS:
                continue
            l2, a2, b2 = medir(o)
            if abs(l2 - lado) <= SEPARACION_MAXIMA_M and min(b, b2) - max(a, a2) >= 0.5 * min(b - a, b2 - a2):
                vecinas.append(l2)
        q["serie"] = any(abs(v - lado) >= SEPARACION_MINIMA_M for v in vecinas)
        if q["serie"]:   # lineas distintas alrededor de esta (a 3 m o mas entre si)
            n, ultima = 0, None
            for v in sorted(vecinas + [lado]):
                if ultima is None or v - ultima >= SEPARACION_MINIMA_M:
                    n, ultima = n + 1, v
            lineas = max(lineas, n)
    segundos, fin = 0.0, None
    for q in ps:
        if q["serie"]:
            segundos += q["t1"] - q["t0"]
            if fin is not None and 0 < q["t0"] - fin <= rh.PAUSA_GIRO_CABECERA_S:
                segundos += q["t0"] - fin
            fin = q["t1"]
    return lineas, segundos / 3600


def en_taller_externo(lon, lat):
    for t in rh.CONFIG.get("talleres_externos", []):
        if math.hypot(*rh.punto_a_metros((lon, lat), (t["lon"], t["lat"]))) <= t.get("radio_m", 300):
            return True
    return False


def resumir_dia(mensajes, p_llave, patio, indice=None, geocercas=()):
    """Lo que hizo una maquina en un dia segun su motor. mensajes: los de Wialon,
    en orden de hora. None si no encendio el motor ni se movio en un campo."""
    p_volt = wd.parametro_voltaje(mensajes)
    umbral = wd.umbral_motor(mensajes, p_volt)
    seg = {"campo": 0.0, "central": 0.0, "taller_externo": 0.0, "traslado": 0.0}
    en_campo, cache = [], {}
    inicio = termino = None

    def lugar(lon, lat):
        k = (round(lon, 4), round(lat, 4))
        if k not in cache:
            cache[k] = ("central" if patio and rh.distancia_al_patio((lon, lat), patio) <= rh.MARGEN_SALIDA_PATIO_M
                        else "taller_externo" if en_taller_externo(lon, lat) else "campo")
        return cache[k]

    con_pos = [m for m in mensajes if wd.posicion(m)]
    for a, b in zip(con_pos, con_pos[1:]):
        dt = b["t"] - a["t"]
        encendido = wd.motor(a, p_llave, p_volt, umbral)
        if encendido is None:   # sin voltaje: solo la llave
            encendido = wd.llave(a, p_llave)
        if not encendido or not 0 < dt <= HUECO_MAXIMO_S:
            continue
        pa, pb = wd.posicion(a), wd.posicion(b)
        tipo = lugar(*pa)
        entre = math.hypot(*rh.punto_a_metros(pb, pa)) / dt * 3.6
        if tipo == "campo" and max(wd.velocidad(a), entre) > rh.VELOCIDAD_MAXIMA_TRABAJO_KMH:
            tipo = "traslado"
        seg[tipo] += dt
        if tipo == "campo":
            inicio = inicio or a["t"]
            termino = b["t"]
            en_campo.append((a["t"], *pa))
    horas_geo = {}
    if indice is not None and con_pos:
        puntos = [{"punto": wd.posicion(m), "t": m["t"]} for m in con_pos]
        horas_geo = rh.resumen_dia_flota(puntos, indice, geocercas, patio)["horas_geocercas"]
    if max(seg.values()) < 180 and not horas_geo:   # menos de 3 min de motor: nada que guardar
        return None
    lineas, en_pasadas = 0, 0.0
    if en_campo:
        ref = en_campo[0][1:]
        lineas, en_pasadas = trabajo_en_pasadas([(t, *rh.punto_a_metros((lon, lat), ref)) for t, lon, lat in en_campo])
    horas = seg["campo"] / 3600
    alcanza = horas >= HORAS_DIA_TRABAJADO
    d = {"motor": round(horas, 2), "lineas": lineas,
         "en_pasadas": round(en_pasadas, 2),
         "trabajo": alcanza and lineas >= LINEAS_MINIMAS and en_pasadas >= HORAS_MINIMAS_EN_PASADAS,
         "horas_geocercas": horas_geo}
    if alcanza and not d["trabajo"]:
        d["dudoso"] = True
    for k in ("central", "taller_externo", "traslado"):
        if seg[k] >= 180:
            d["motor_" + k] = round(seg[k] / 3600, 2)
    if en_campo:
        hora = lambda t: datetime.fromtimestamp(t, rh.ZONA_HORARIA).strftime("%H:%M")
        medio = sorted(en_campo, key=lambda p: p[1])[len(en_campo) // 2]
        d.update(inicio=hora(inicio), termino=hora(termino), lon=round(medio[1], 5), lat=round(medio[2], 5))
    if p_volt is None:
        d["sin_voltaje"] = True
    if rh.MODO_DIAGNOSTICO:
        d["_puntos"] = [[t, round(lon, 6), round(lat, 6)] for t, lon, lat in en_campo]
    return d


def completar(sid, desde, hasta, datos=None):
    """Baja (solo lectura) y guarda los dias de desde a hasta. Si una maquina
    falla, queda lo que habia de ese dia y se avisa en el registro."""
    datos = datos if datos is not None else cargar()
    geocercas = rh.obtener_geocercas(sid)
    patio = next((g for g in rh.obtener_geocercas(sid, filtrar=False)
                  if g["nombre"].strip().lower() == rh.GEOCERCA_PATIO.strip().lower()), None)
    if patio is None:
        raise RuntimeError("No esta la geocerca de la central: no se guardan horas para no contar el taller.")
    indice = rh.indice_geocercas(geocercas)
    ultimos = rh.ultimos_mensajes(sid)

    def una_maquina(unidad):
        """[(fecha, resumen o None)] de los dias leidos bien, y cuantos fallaron."""
        t_ultimo = (ultimos.get(unidad["id"]) or (None,))[0]
        p_llave, dia, salida, malos = None, desde, [], 0
        while dia <= hasta:
            inicio = datetime(dia.year, dia.month, dia.day, tzinfo=rh.ZONA_HORARIA).timestamp()
            hecho = dia
            dia += timedelta(days=1)
            if not t_ultimo or t_ultimo < inicio:
                continue
            try:
                if p_llave is None:
                    p_llave = wd.parametro_llave(wd.ficha_unidad(sid, unidad["id"]))
                salida.append((hecho.isoformat(), resumir_dia(wd.mensajes_dia(sid, unidad["id"], hecho),
                                                              p_llave, patio, indice, geocercas)))
            except Exception as e:
                malos += 1
                print(f"HORAS | {hecho} | {unidad['nombre']}: ERROR {type(e).__name__}")
        return salida, malos

    fallas = 0
    with ThreadPoolExecutor(max_workers=DESCARGAS_A_LA_VEZ) as grupo:
        for unidad, (dias, malos) in zip(rh.UNIDADES, grupo.map(una_maquina, rh.UNIDADES)):
            fallas += malos
            for fecha, d in dias:
                del_dia = datos["dias"].setdefault(fecha, {})
                if d:
                    PUNTOS.append([fecha, unidad["nombre"], d.pop("_puntos", None)])
                    del_dia[unidad["nombre"]] = d
                    print(f"HORAS | {fecha} | {unidad['nombre']} | {json.dumps(d, ensure_ascii=False)}")
                else:
                    del_dia.pop(unidad["nombre"], None)
    return datos, fallas


def main():
    ayer = datetime.now(rh.ZONA_HORARIA).date() - timedelta(days=1)
    datos = cargar()
    ini, fin = (os.environ.get(v, "").strip() for v in ("FECHA_INICIO_MANUAL", "FECHA_FIN_MANUAL"))
    hasta = min(date.fromisoformat(fin), ayer) if fin else ayer
    if ini:
        desde = date.fromisoformat(ini)
    else:
        repaso = ayer - timedelta(days=DIAS_REPASO - 1)
        ultimo = max(datos["dias"], default=None)
        # Si la corrida no salio unos dias, se completan solos.
        desde = min(repaso, date.fromisoformat(ultimo) + timedelta(days=1)) if ultimo else repaso
    datos, fallas = completar(rh.wialon_login(rh.TOKEN), desde, hasta, datos)
    guardar(datos)
    if rh.MODO_DIAGNOSTICO:
        with open("casos_diagnostico.json", "w", encoding="utf-8") as f:
            json.dump(PUNTOS, f)
    print(f"Horas de motor guardadas del {desde} al {hasta}: {len(datos['dias'])} dias en total, {fallas} fallas.")


if __name__ == "__main__":
    main()
