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
# Prueba (diagnostico): solo las maquinas cuyo nombre empieza asi (separadas por coma),
# con sus puntos en el registro y sin guardar nada.
PRUEBA_MAQUINAS = [x.strip() for x in os.environ.get("PRUEBA_PASADAS_UNIDAD", "").split(",") if x.strip()]
HUECO_MAXIMO_S = 900           # entre dos mensajes; mas que esto no cuenta (igual que wialon_drive.py)
# Para reconocer pasadas con la maquina a cualquier velocidad de trabajo.
PASO_MINIMO_M = 8              # un punto cada 8 m o mas (quita el temblor del GPS detenido)
SALTO_MAXIMO_M = 200
LARGO_MINIMO_PASADA_M = 25
GIRO_MAXIMO_GRADOS = 25
MISMO_RUMBO_GRADOS = 12
SEPARACION_MINIMA_M = 3        # menos que esto es la misma huella
# Trabajo lento (picado ~0,6 km/h; poda y shaker 3 a 7). El trabajo mas rapido ya se cuenta
# por sus horas en movimiento; por los caminos del campo se anda a 8 km/h o mas.
VELOCIDAD_MAXIMA_PASADA_KMH = 8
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
    ps = [{"p": (p0, p1), "rumbo": rumbo, "t0": t0, "t1": t1, "serie": False}
          for p0, p1, rumbo, t0, t1 in pasadas(puntos)
          if math.dist(p0, p1) / max(1, t1 - t0) * 3.6 <= VELOCIDAD_MAXIMA_PASADA_KMH]
    lineas = 0
    for q in ps:
        r = math.radians(q["rumbo"])
        ux, uy = math.cos(r), math.sin(r)
        ox, oy = q["p"][0]
        largo = math.dist(*q["p"])
        separaciones = [0.0]
        for o in ps:
            if o is q or diferencia_rumbo(q["rumbo"], o["rumbo"], 180) > MISMO_RUMBO_GRADOS:
                continue
            # La otra pasada vista desde esta: (avance a lo largo, distancia al costado).
            (a0, l0), (a1, l1) = sorted(((x - ox) * ux + (y - oy) * uy, (y - oy) * ux - (x - ox) * uy) for x, y in o["p"])
            desde, hasta = max(a0, 0.0), min(a1, largo)
            if hasta - desde < 0.5 * min(largo, a1 - a0):
                continue
            costado = [l0 + (l1 - l0) * (k - a0) / (a1 - a0) for k in (desde, hasta)]
            # Al costado de punta a punta: si se cruza o se pega es la misma huella.
            if costado[0] * costado[1] <= 0 or min(map(abs, costado)) < SEPARACION_MINIMA_M:
                continue
            if min(map(abs, costado)) <= SEPARACION_MAXIMA_M:
                separaciones.append(sum(costado) / 2)
        if len(separaciones) > 1:
            q["serie"] = True
            n, ultima = 0, None
            for v in sorted(separaciones):   # lineas distintas: a 3 m o mas entre si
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
    if PRUEBA_MAQUINAS:
        d["_puntos"] = " ".join(f"{t},{lon:.6f},{lat:.6f}" for t, lon, lat in en_campo)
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
    unidades = [u for u in rh.UNIDADES if not PRUEBA_MAQUINAS or any(u["nombre"].startswith(p) for p in PRUEBA_MAQUINAS)]
    with ThreadPoolExecutor(max_workers=DESCARGAS_A_LA_VEZ) as grupo:
        for unidad, (dias, malos) in zip(unidades, grupo.map(una_maquina, unidades)):
            fallas += malos
            for fecha, d in dias:
                del_dia = datos["dias"].setdefault(fecha, {})
                if d:
                    puntos = d.pop("_puntos", None)
                    if puntos:
                        print(f"PUNTOS | {fecha} | {unidad['nombre']} | {puntos}")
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
    if not PRUEBA_MAQUINAS:
        guardar(datos)
    print(f"Horas de motor guardadas del {desde} al {hasta}: {len(datos['dias'])} dias en total, {fallas} fallas.")


if __name__ == "__main__":
    main()
