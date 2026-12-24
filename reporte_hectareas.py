"""
reporte_hectareas.py

Calcula las hectareas trabajadas por dia y por maquina, usando geocercas
reales (dibujadas por el usuario en Wialon) como borde de cada cuartel, y
deteccion automatica de hileras para saber cuanto se avanzo cuando el
cuartel no se completa entero.

Como funciona, en resumen:
  1. Descarga las geocercas (cuarteles reales) desde Wialon, con su nombre,
     su contorno y su area exacta.
  2. Descarga el track GPS del dia desde Wialon (una maquina a la vez).
  3. Para cada geocerca, filtra los puntos del track que caen DENTRO de su
     contorno. Todo lo que quede afuera (caminos, galpon, traslados) se
     descarta automaticamente, sin depender de reglas de velocidad ni
     distancias.
  4. Dentro de cada geocerca, separa el track en tramos usando los giros
     (cambios de rumbo) como frontera: cada tramo recto entre dos giros es
     una pasada candidata por una hilera. Se descartan ademas los tramos
     muy rapidos (traslado dentro de la misma geocerca, ej. camino interno).
  5. Compara cada tramo contra las hileras ya conocidas de esa
     maquina+geocerca (guardadas en un archivo de memoria) y lo asigna a
     la que corresponda, o crea una hilera nueva si no calza con ninguna.
     El largo conocido de cada hilera crece con cada pasada nueva.
  6. Mide la cobertura sobre una grilla de celdas de 1 m dentro de cada
     geocerca: cada hilera marca una franja de un espaciado de ancho
     (alargada hasta el borde si llega a la cabecera), se rellenan las
     franjas sin marcar mas angostas que un espaciado, y se unen las
     celdas de TODAS las maquinas (una hilera repetida cuenta una vez).
  7. Avance del cuartel = celdas trabajadas / celdas de la geocerca. Las
     hectareas nuevas de cada dia se acreditan a la maquina que cubrio
     primero esas celdas (los dias se procesan en orden cronologico).
  8. Exporta un Excel y un mapa KML para revisar.

COMO SE USA (ver tambien LEEME.txt):
  1. Dibuja una geocerca en Wialon por cada cuartel real (Geocercas ->
     Crear geocerca -> poligono sobre el contorno del cuartel).
  2. Completa config.json con tu token y los datos de tus maquinas.
  3. Corre en la terminal:  python3 reporte_hectareas.py
  4. Revisa el Excel que se genera en la carpeta "reportes".

La "memoria" de cada combinacion maquina+cuartel se guarda en la carpeta
"memoria_hileras/". No la borres: ahi es donde el programa va aprendiendo
el largo real de cada hilera con cada corrida.
"""

import hashlib
import json
import math
import os
import re
import statistics
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone

import numpy as np
import requests
import pandas as pd

# ---------------------------------------------------------------------------
# Carga de configuracion
# ---------------------------------------------------------------------------

CARPETA_BASE = os.path.dirname(os.path.abspath(__file__))
RUTA_CONFIG = os.path.join(CARPETA_BASE, "config.json")
CARPETA_MEMORIA = os.path.join(CARPETA_BASE, "memoria_hileras")
CARPETA_REPORTES = os.path.join(CARPETA_BASE, "reportes")
CARPETA_DATOS = os.path.join(CARPETA_BASE, "docs", "datos")
RUTA_HISTORICO = os.path.join(CARPETA_DATOS, "historico.json")
RUTA_AVANCE_CUARTELES = os.path.join(CARPETA_DATOS, "avance_cuarteles.json")
# Estado del avance por geocerca + labor (maximo alcanzado, pasadas de barrido).
RUTA_ESTADO_AVANCE = os.path.join(CARPETA_MEMORIA, "_avance_por_labor.json")
# Geocercas ya conocidas (por id de Wialon): las nuevas se calculan con los
# ultimos DIAS_GEOCERCA_NUEVA dias.
RUTA_GEOCERCAS_CONOCIDAS = os.path.join(CARPETA_MEMORIA, "_geocercas_conocidas.json")
# Resultado de la regla de geocercas superpuestas (se recalcula solo si cambian
# las geocercas de Wialon).
RUTA_SUPERPOSICIONES = os.path.join(CARPETA_MEMORIA, "_superposiciones.json")
# Separacion tipica de cada maquina cada dia, medida en todas las geocercas que
# recorrio (el tractor puede ir y volver entre geocercas vecinas).
RUTA_ESTILOS = os.path.join(CARPETA_MEMORIA, "_estilo_maquinas.json")
ESTILOS = {}  # "maquina||AAAA-MM-DD" -> separacion tipica (m)
INTERVALOS_GPS = {}  # "maquina||AAAA-MM-DD" -> segundos entre puntos GPS (mediana del dia)
ESTILOS_CAMPO = {}  # "raiz||labor||geocerca||maquina" -> separacion tipica con patron claro (m)
# Copia de ESTILOS_CAMPO tomada al empezar cada dia: el patron del campo que usa
# un cuartel no depende del orden en que se calculan los cuarteles ese dia.
ESTILOS_CAMPO_REFERENCIA = {}
# Panel de la web: maquinas en el patio y trabajo fuera de geocercas.
RUTA_ESTADO_MAQUINAS = os.path.join(CARPETA_DATOS, "estado_maquinas.json")
# Tablero de la flota (pestana "Flota" de la web): estado, ultima conexion,
# ubicacion y lo que hizo cada maquina en los ultimos 30 dias.
RUTA_FLOTA = os.path.join(CARPETA_DATOS, "flota.json")
# Llegada al patio CYH de cada maquina (no se pierde a los 30 dias del tablero;
# se cierra solo cuando el GPS la ve fuera del patio). Pedido del usuario 4-dic-2026.
RUTA_LLEGADAS_CYH = os.path.join(CARPETA_DATOS, "llegadas_cyh.json")
# Contorno de todas las geocercas en uso (mapas del informe para el cliente).
RUTA_GEOCERCAS_WEB = os.path.join(CARPETA_DATOS, "geocercas.json")
# Ultimo dia que proceso la corrida de la noche (lo lee el correo diario y
# evita procesar dos veces el mismo dia si la lanzan Cloudflare y GitHub).
RUTA_ULTIMA_CORRIDA = os.path.join(CARPETA_DATOS, "ultima_corrida.json")

with open(RUTA_CONFIG, "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

WIALON_HOST = CONFIG.get("host", "https://hst-api.wialon.com")

# En la nube (GitHub Actions), el token viene del secreto WIALON_TOKEN, no
# del archivo config.json (que no debe llevar el token cuando se sube a
# GitHub). Localmente, sigue funcionando igual que siempre con config.json.
MODO_NUBE = bool(os.environ.get("WIALON_TOKEN"))
TOKEN = os.environ.get("WIALON_TOKEN") or CONFIG["token"]

# Lista de {"id", "nombre", "labor"}. La labor se edita en config.json. Las
# maquinas con labor "No incluir" no se procesan.
LABOR_NO_INCLUIR = "No incluir"
LABOR_CON_PASADAS = CONFIG.get("labor_con_pasadas", "Barrido")
UNIDADES = [u for u in CONFIG["unidades"] if u.get("labor") != LABOR_NO_INCLUIR]
LABOR_POR_MAQUINA = {u["nombre"]: u.get("labor") or "Sin labor" for u in UNIDADES}
# Maquinas SIN GPS (pedido del usuario 23-nov-2026, ej. "Tractor 12 Agrotron 185"):
# solo van en Operacion (app, planilla y Agenda) con operador, campo y destino a
# mano. No tienen unidad en Wialon: nunca entran al calculo de hectareas, al
# tablero de la flota ni a las alertas de GPS. Su labor sale del implemento.
MAQUINAS_SIN_GPS = {m["nombre"]: m for m in CONFIG.get("maquinas_sin_gps", [])}


def labor_sin_gps(nombre, implemento=""):
    """Labor de una maquina sin GPS segun su implemento (Plantadora -> Plantacion)."""
    imps = (MAQUINAS_SIN_GPS.get(nombre) or {}).get("implementos") or {}
    return imps.get((implemento or "").strip(), "")
# Recalculo de solo algunas labores (ej. "Poda,Picado,Barrido"): solo se bajan y
# procesan esas maquinas; el avance, los mapas y la web se arman con la memoria
# de todas. No se toca el panel de maquinas ni se calculan geocercas nuevas.
LABORES_RECALCULO = [l.strip() for l in os.environ.get("LABORES_RECALCULO", "").split(",") if l.strip()]
UNIDADES_A_CALCULAR = [u for u in UNIDADES if not LABORES_RECALCULO or (u.get("labor") or "Sin labor") in LABORES_RECALCULO]
# Recuperacion manual de geocercas (nuevas o con trabajo anterior a los 30 dias
# automaticos): lista de nombres, campos ("Avoamerica") o rangos ("Candelaria
# 5-12"); se calculan solo ellas, en todas las labores, desde fecha_inicio.
RECUPERAR_GEOCERCAS = os.environ.get("RECUPERAR_GEOCERCAS", "").strip()


def labor_de(unidad):
    return unidad.get("labor") or "Sin labor"


# ---------------------------------------------------------------------------
# Temporadas por labor (reglas del usuario, 21-oct-2026; ver CLAUDE.md)
# ---------------------------------------------------------------------------
# Cada labor parte de cero en su temporada: la memoria de hileras, la
# cobertura y el avance se guardan con la clave "labor|temporada" (y
# "|repasoN" para un repaso). El barrido no cambia (pasadas, 30 dias).
LABOR_RALEO = "Raleo"
LABOR_RECOLECCION_TRACTOR = "Recolección (tractor con recogedora)"
LABOR_REVISAR = "Revisar labor"
# Calendario de temporadas (regla del usuario 21-oct-2026), editable en
# config.json -> calendario_labores (26-oct-2026): "meses" = [desde, hasta] de
# cada labor; "inicio_mes" = mes en que empieza la temporada (poda y picado de
# abril a marzo: "2026-27"; las demas, el anio). Shacker SBS fuera de cosecha y
# raleo = "Revisar labor" (con alarma, sin sumar).
CALENDARIO_DEFECTO = {
    "meses": {"Cosecha con recibidor": [1, 5], LABOR_RALEO: [9, 11], "Picado": [4, 10], "Poda": [4, 10],
              "Remecido de suelo": [1, 5], "Recolección": [1, 5], LABOR_RECOLECCION_TRACTOR: [1, 5]},
    "inicio_mes": {"Picado": 4, "Poda": 4},
}
CALENDARIO = {**CALENDARIO_DEFECTO, **CONFIG.get("calendario_labores", {})}
MESES_TEMPORADA = {k: tuple(v) for k, v in CALENDARIO["meses"].items()}
INICIO_TEMPORADA = dict(CALENDARIO.get("inicio_mes", {}))
LABORES_TRACTOR = ("Picado", "Poda")
# Shakers (cosecha con recibidor y remecido de suelo): si ya trabajaron en el
# campo en la temporada de cosecha, un tractor de picado/poda en ene-may es
# recoleccion con recogedora.
# Regla del usuario 26-oct-2026: solo el remecido (Shacker de Suelo, Shaker
# Orchard Rite) deja la fruta en el suelo; el Shacker SBS (cosecha con
# recibidor) no, asi que despues de un SBS el tractor sigue picando.
LABORES_SHAKER = ("Remecido de suelo",)
# Labores sin repaso (regla del usuario 26-oct-2026): se poda/pica una vez por
# temporada; volver al cuartel es terminar lo que faltaba (no suma ni alarma).
LABORES_SIN_REPASO = ("Poda", "Picado")
# Recoleccion (recogedoras y tractor con recogedora): tambien es repaso si
# antes hubo un repaso de remecido en ese cuartel (fruta nueva en el suelo).
LABORES_RECOLECCION = ("Recolección", "Recolección (tractor con recogedora)")
# Reglas de calculo (patron, entrehilera) de cada labor de temporada.
REGLA_DE_LABOR = {LABOR_RALEO: "Cosecha con recibidor", LABOR_RECOLECCION_TRACTOR: "Recolección"}
# (campo, anio) -> primer dia (AAAA-MM-DD) en que trabajo un shaker en ese
# campo en la temporada de cosecha. Se guarda en memoria_hileras/_temporadas.json.
SHAKERS_POR_CAMPO = {}
# Alarmas para el correo y la pagina: fuera de temporada, revisar labor, repaso.
ALARMAS = []
# Repaso: al menos estas pasadas en paralelo, en hileras distintas, en el dia.
MINIMO_PASADAS_REPASO = 3


def en_temporada(labor, fecha):
    desde, hasta = MESES_TEMPORADA.get(labor, (1, 12))
    return desde <= fecha.month <= hasta if desde <= hasta else (fecha.month >= desde or fecha.month <= hasta)


def temporada_de(labor, fecha):
    """Picado y poda: de abril a marzo ("2026-27"); las demas, el anio."""
    inicio = INICIO_TEMPORADA.get(labor, 1)
    if inicio > 1:
        anio = fecha.year if fecha.month >= inicio else fecha.year - 1
        return f"{anio}-{(anio + 1) % 100:02d}"
    return str(fecha.year)


def labor_del_dia(unidad, fecha, campo):
    """Labor de la maquina ese dia segun la temporada:
    - Shacker SBS: ene-may cosecha; sep-nov raleo; jun-ago y dic "Revisar labor".
    - Tractor de PICADO en ene-may en un campo donde ya paso un Shacker de
      Suelo o el Shaker Orchard Rite (remecido) desde el 1 de enero:
      recoleccion (tractor con recogedora). Los tractores de PODA siempre
      son poda (regla del usuario 26-oct-2026).
    - Las demas, su labor de config.json."""
    base = labor_de(unidad)
    if base == "Cosecha con recibidor":
        if en_temporada(base, fecha):
            return base
        if en_temporada(LABOR_RALEO, fecha):
            return LABOR_RALEO
        return LABOR_REVISAR
    if base == "Picado" and en_temporada(LABOR_RECOLECCION_TRACTOR, fecha):
        inicio = SHAKERS_POR_CAMPO.get(f"{campo}||{fecha.year}")
        if inicio and inicio <= fecha.isoformat():
            return LABOR_RECOLECCION_TRACTOR
    return base


def clave_labor(labor, fecha, unidad=None, repaso=0):
    """Clave de memoria y avance: "Picado|2026-27", "Raleo|2026|repaso1",
    "Revisar labor|Cosecha con recibidor|2026"; el barrido queda "Barrido"."""
    if labor == LABOR_CON_PASADAS:
        return labor
    if labor == LABOR_REVISAR:
        return f"{labor}|{labor_de(unidad)}|{fecha.year}"
    clave = f"{labor}|{temporada_de(labor, fecha)}"
    return f"{clave}|repaso{repaso}" if repaso else clave


def labor_visible(clave):
    return clave.split("|")[0]


def temporada_de_clave(clave):
    partes = clave.split("|")
    if partes[0] == LABOR_REVISAR:
        return partes[2] if len(partes) > 2 else None
    return partes[1] if len(partes) > 1 else None


def repaso_de_clave(clave):
    m = re.search(r"\|repaso(\d+)$", clave)
    return int(m.group(1)) if m else 0


def regla_de(clave):
    """Labor cuyas reglas de calculo usa la clave (patron, entrehilera)."""
    partes = clave.split("|")
    if partes[0] == LABOR_REVISAR and len(partes) > 1:
        return partes[1]
    return REGLA_DE_LABOR.get(partes[0], partes[0])


# Trabajo que el usuario confirmo en terreno que no fue trabajo (ej. vueltas de
# cabecera y esquinas cortadas al trabajar la geocerca vecina): esos dias, esas
# maquinas no cuentan en esas geocercas. Con GPS de un punto cada 30-60 s no se
# puede separar automaticamente en cuarteles chicos.
TRABAJO_DESCARTADO = CONFIG.get("trabajo_descartado", [])


def trabajo_descartado(nombre_maquina, fecha_str, nombre_geocerca):
    normalizar = lambda t: unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower().strip()
    maquina, geocerca = normalizar(nombre_maquina), normalizar(nombre_geocerca)
    return any(regla.get("fecha") == fecha_str
               and any(maquina.startswith(normalizar(m)) for m in regla.get("maquinas", []))
               and any(geocerca == normalizar(g) for g in regla.get("geocercas", []))
               for regla in TRABAJO_DESCARTADO)

if MODO_NUBE:
    fecha_manual_inicio = os.environ.get("FECHA_INICIO_MANUAL", "").strip()
    fecha_manual_fin = os.environ.get("FECHA_FIN_MANUAL", "").strip()
    if fecha_manual_inicio and fecha_manual_fin:
        FECHA_INICIO = datetime.strptime(fecha_manual_inicio, "%Y-%m-%d")
        FECHA_FIN = datetime.strptime(fecha_manual_fin, "%Y-%m-%d")
    else:
        # Ayer en hora de Chile (el dia va de 00:00 a 24:00 de Chile).
        from zoneinfo import ZoneInfo
        ayer_chile = datetime.now(ZoneInfo(CONFIG.get("zona_horaria", "America/Santiago"))).date() - timedelta(days=1)
        FECHA_INICIO = FECHA_FIN = datetime(ayer_chile.year, ayer_chile.month, ayer_chile.day)
else:
    FECHA_INICIO = datetime.strptime(CONFIG["fecha_inicio"], "%Y-%m-%d")
    FECHA_FIN = datetime.strptime(CONFIG["fecha_fin"], "%Y-%m-%d")

# Parametros de calibracion (ajustables en config.json si hace falta)
UMBRAL_GIRO_GRADOS = CONFIG.get("umbral_giro_grados", 25)
TOLERANCIA_LATERAL_M = CONFIG.get("tolerancia_lateral_m", 1.5)
TOLERANCIA_ANGULO_GRADOS = CONFIG.get("tolerancia_angulo_grados", 20)
LARGO_MINIMO_TRAMO_M = CONFIG.get("largo_minimo_tramo_m", 8)
GAP_MAXIMO_HILERA_M = CONFIG.get("gap_maximo_hilera_m", 100)
VELOCIDAD_MAXIMA_TRABAJO_KMH = CONFIG.get("velocidad_maxima_trabajo_kmh", 14)
MINIMO_PUNTOS_EN_GEOCERCA = CONFIG.get("minimo_puntos_en_geocerca", 3)
# Distancia maxima entre el extremo de una hilera y el borde de la geocerca
# (en la posicion de ESA hilera) para considerar que la hilera llego al final
# (cabecera + distancia entre puntos GPS).
TOLERANCIA_CABECERA_M = CONFIG.get("tolerancia_cabecera_m", 20)
CUARTELES_INCLUIDOS = [n.strip().lower() for n in CONFIG.get("cuarteles_incluidos", [])]
# Geocercas que no son cuarteles (patios, agregados "Completo"/"Total"): por
# nombre exacto o por patron (expresion regular, sin distinguir mayusculas).
GEOCERCAS_EXCLUIDAS = {n.strip().lower() for n in CONFIG.get("geocercas_excluidas", [])}
PATRONES_GEOCERCAS_EXCLUIDAS = [re.compile(p, re.IGNORECASE) for p in CONFIG.get("patrones_geocercas_excluidas", [])]
UMBRAL_CIERRE_PORCENTAJE = CONFIG.get("umbral_cierre_porcentaje", 0.95)
# Pasadas a menos de esta distancia lateral se consideran la misma hilera
# fisica (el GPS a veces parte una hilera en varias lineas paralelas).
TOLERANCIA_MISMA_HILERA_M = CONFIG.get("tolerancia_misma_hilera_m", 1.5)
# Grilla para medir la cobertura, y espaciado a usar cuando no se puede medir.
TAMANO_CELDA_M = CONFIG.get("tamano_celda_m", 1.0)
# En geocercas muy grandes la celda se agranda para no pasar de este numero
# de celdas (memoria y tiempo acotados).
MAXIMO_CELDAS_GRILLA = CONFIG.get("maximo_celdas_grilla", 400000)
MAXIMO_HILERAS_KML_GENERAL = CONFIG.get("maximo_hileras_kml_general", 150000)
# Modo diagnostico: solo lee de Wialon (geocercas y disponibilidad de datos
# GPS) e imprime un resumen; no calcula ni guarda nada.
MODO_DIAGNOSTICO = os.environ.get("MODO_DIAGNOSTICO", "").strip().lower() in ("1", "true", "si")
ESPACIADO_HILERAS_DEFECTO_M = CONFIG.get("espaciado_hileras_defecto_m", 4.0)
# Ancho que se asume para cada hilera: el espaciado medido, acotado a este
# rango (nunca mas de 5 m). Con menos de MINIMO_HILERAS_ESPACIADO hileras se
# usa el valor por defecto.
ESPACIADO_MINIMO_M = CONFIG.get("espaciado_minimo_m", 2.5)
ESPACIADO_MAXIMO_M = CONFIG.get("espaciado_maximo_m", 5.0)
MINIMO_HILERAS_ESPACIADO = CONFIG.get("minimo_hileras_espaciado", 10)
# Una pasada cuenta si tiene al menos MINIMO_PARALELAS_SERIE pasadas paralelas
# de la misma maquina a menos de DISTANCIA_MAXIMA_SERIE_M (trabajo en serie,
# aunque se salte hileras). Las pasadas aisladas (traslados por el borde o por
# el medio) no cuentan.
MINIMO_PARALELAS_SERIE = CONFIG.get("minimo_paralelas_serie", 2)
# Franja junto al limite de la geocerca (cabeceras, bordes que no se
# alcanzan a marcar): cuenta como trabajada hasta esta distancia del limite,
# solo donde el trabajo cubierto llega hasta ella.
FRANJA_BORDE_M = CONFIG.get("franja_borde_m", 8)
# Dos estilos de trabajo (solo poda y picado, LABORES_CON_PATRON):
#   - hileras pegadas (separacion tipica entre pasadas vecinas menor que
#     SEPARACION_PATRON_ANCHO_M, ej. Aurora): no se rellena; un hueco de una o
#     mas hileras es trabajo pendiente.
#   - patron ancho (saltandose varias hileras, ej. Solfrut, Longavi 8): todos
#     los huecos entre la primera y la ultima pasada cuentan como trabajados,
#     aunque la separacion varie, hasta un limite de seguridad.
LABORES_CON_PATRON = CONFIG.get("labores_con_patron", ["Poda", "Picado"])
# Cosecha con recibidor: el recibidor (sin GPS) va por el otro lado de la
# hilera. Cuando cosechan hacia el otro lado, el shaker se salta la
# entrehilera por donde paso el recibidor: un hueco de una sola entrehilera
# entre pasadas de shaker cuenta como trabajado; huecos mas grandes no.
LABOR_CON_RECIBIDOR = CONFIG.get("labor_con_recibidor", "Cosecha con recibidor")
# Labores con la regla del hueco de una entrehilera: cosecha con recibidor, y
# remecido de suelo (el shaker puede trabajar junto con otra maquina y saltarse
# la entrehilera que hace la otra).
LABORES_HUECO_ENTREHILERA = CONFIG.get("labores_hueco_entrehilera", [LABOR_CON_RECIBIDOR, "Remecido de suelo"])
# GPS que mandan puntos muy seguido (ej. cada 3 s) con la maquina detenida
# (el shaker para en cada arbol): el "baile" del GPS parece giros y parte el
# recorrido. Un punto nuevo solo cuenta si la maquina se movio al menos esto.
MOVIMIENTO_MINIMO_PUNTO_M = CONFIG.get("movimiento_minimo_punto_m", 3)
# Maquina que solo paso por el borde: si todas sus pasadas en un cuartel
# estan a menos de esta distancia del limite y son menos de
# MAXIMO_PASADAS_SOLO_BORDE, no cuentan (ej. SBS 13 en Don Cristobal Larrain).
# En cuarteles chicos o angostos todo queda cerca del limite: ahi la distancia
# es como maximo esta fraccion de la profundidad del cuartel (distancia de su
# centro al limite).
DISTANCIA_SOLO_BORDE_M = CONFIG.get("distancia_solo_borde_m", 15)
FRACCION_PROFUNDIDAD_SOLO_BORDE = CONFIG.get("fraccion_profundidad_solo_borde", 1 / 3)
MAXIMO_PASADAS_SOLO_BORDE = CONFIG.get("maximo_pasadas_solo_borde", 10)
# Patron del campo: en cuarteles del mismo campo (misma raiz del nombre) y la
# misma labor el patron suele ser parecido. Con menos de
# LINEAS_PATRON_CLARO lineas en el cuartel se usa el patron del campo.
LINEAS_PATRON_CLARO = CONFIG.get("lineas_patron_claro", 15)
TOLERANCIA_RECIBIDOR_M = CONFIG.get("tolerancia_recibidor_m", 2)
ENTREHILERA_MINIMA_M = CONFIG.get("entrehilera_minima_m", 4)
ENTREHILERA_MAXIMA_M = CONFIG.get("entrehilera_maxima_m", 10)
SEPARACION_PATRON_ANCHO_M = CONFIG.get("separacion_patron_ancho_m", 7)
HUECO_MAXIMO_PATRON_ANCHO_M = CONFIG.get("hueco_maximo_patron_ancho_m", 75)
# Hileras pegadas con GPS espaciado (la maquina deja al menos PASO_GPS_ESPACIADO_M
# entre puntos, ej. un punto por minuto): un hueco de hasta HILERAS_HUECO_GPS_ESPACIADO
# hileras entre dos pasadas vecinas cuenta como trabajado (regla del usuario,
# 2-oct-2026: el GPS no alcanza a mostrar todas las pasadas en un cuartel chico).
PASO_GPS_ESPACIADO_M = CONFIG.get("paso_gps_espaciado_m", 20)  # solo si no se conoce el intervalo
INTERVALO_GPS_ESPACIADO_S = CONFIG.get("intervalo_gps_espaciado_s", 30)
# Con pocas pasadas, la separacion propia se usa si calza con la de la maquina
# ese dia (+-25 %); si no, la del campo (regla del usuario, 5-oct-2026).
COINCIDENCIA_PATRON_DIA = CONFIG.get("coincidencia_patron_dia", 0.25)
HILERAS_HUECO_GPS_ESPACIADO = CONFIG.get("hileras_hueco_gps_espaciado", 3)
MINIMO_LINEAS_PATRON_REGULAR = CONFIG.get("minimo_lineas_patron_regular", 5)
# Pasadas por el contorno (a menos de esta distancia del limite y paralelas a
# el) nunca cuentan.
DISTANCIA_CONTORNO_M = CONFIG.get("distancia_contorno_m", 2)
# Patio donde se guardan las maquinas (no es cuartel; se usa para el panel).
GEOCERCA_PATIO = CONFIG.get("geocerca_patio", "C&H Maquinaria")
# Trabajo fuera de geocercas: una zona cuenta como trabajo si tiene al menos
# MINIMO_PASADAS_TRABAJO pasadas que cuentan (rectas, paralelas, a velocidad
# de trabajo; las mismas reglas de las hileras). Las alertas se guardan
# DIAS_ALERTAS dias.
MINIMO_PASADAS_TRABAJO = CONFIG.get("minimo_pasadas_trabajo", 6)
DISTANCIA_ZONA_TRABAJO_M = CONFIG.get("distancia_zona_trabajo_m", 150)
PAUSA_GIRO_CABECERA_S = CONFIG.get("pausa_giro_cabecera_min", 5) * 60
# Para las horas trabajadas solo cuenta el tiempo en movimiento (el GPS de una
# maquina detenida "salta" unos metros y no debe sumar horas).
VELOCIDAD_MINIMA_MOVIMIENTO_KMH = CONFIG.get("velocidad_minima_movimiento_kmh", 1.0)
DIAS_ALERTAS = CONFIG.get("dias_alertas", 30)
# Filtros del panel (se aplican al mostrar; las alertas se guardan completas):
#   - horas minimas de trabajo por dia en esa zona;
#   - que parezca un campo y no un camino de acceso: al menos
#     MINIMO_LINEAS_TRABAJO lineas distintas (a mas de 1,5 m entre si) que
#     cubran al menos ANCHO_MINIMO_TRABAJO_M de ancho.
HORAS_MINIMAS_ALERTA = CONFIG.get("horas_minimas_alerta", 1.0)
MINIMO_LINEAS_TRABAJO = CONFIG.get("minimo_lineas_trabajo", 4)
ANCHO_MINIMO_TRABAJO_M = CONFIG.get("ancho_minimo_trabajo_m", 12)
# Una misma maquina en el mismo lugar (a menos de esta distancia) en dias
# distintos es una sola linea del panel.
DISTANCIA_MISMO_LUGAR_M = CONFIG.get("distancia_mismo_lugar_m", 600)
DIAS_GEOCERCA_NUEVA = CONFIG.get("dias_geocerca_nueva", 30)
# Barrido: los dias se cuentan en hora de Chile.
try:
    from zoneinfo import ZoneInfo
    ZONA_HORARIA = ZoneInfo(CONFIG.get("zona_horaria", "America/Santiago"))
except Exception:
    ZONA_HORARIA = timezone(timedelta(hours=-4))
# Barrido: despues de completar una pasada, lo barrido ese mismo dia cuenta
# como pasada nueva (repaso) solo si por si solo cubre al menos esta fraccion
# del cuartel; si no, es terminar la pasada (el 5 % restante).
FRACCION_REPASO_MISMO_DIA = CONFIG.get("fraccion_repaso_mismo_dia", 0.5)
# Mas de DIAS_VENCE_PASADA dias sin barrer: la pasada abierta se cierra como
# incompleta y el proximo barrido empieza una nueva (regla del usuario, 5-oct-2026).
DIAS_VENCE_PASADA = CONFIG.get("dias_vence_pasada", 30)
# Una pasada (tambien un repaso) solo empieza con un dia de TRABAJO: lo barrido
# ese dia, por si solo, cubre al menos esta fraccion del cuartel. Pasar, girar o
# cortar una esquina no crea pasadas; esos tramos quedan pendientes y se suman
# si dentro de DIAS_VENCE_PASADA dias hay un dia de trabajo.
FRACCION_MINIMA_DIA_TRABAJO = CONFIG.get("fraccion_minima_dia_trabajo", 0.01)


def dia_local(hora_unix):
    return datetime.fromtimestamp(hora_unix, ZONA_HORARIA).date()
DISTANCIA_MAXIMA_SERIE_M = CONFIG.get("distancia_maxima_serie_m", 75)

os.makedirs(CARPETA_MEMORIA, exist_ok=True)
os.makedirs(CARPETA_REPORTES, exist_ok=True)
os.makedirs(CARPETA_DATOS, exist_ok=True)


# ---------------------------------------------------------------------------
# Paso 1: conexion con Wialon
# ---------------------------------------------------------------------------

def wialon_login(token):
    """Autentica con el token y devuelve el session id (sid)."""
    params = json.dumps({"token": token})
    r = requests.get(
        f"{WIALON_HOST}/wialon/ajax.html",
        params={"svc": "token/login", "params": params},
        timeout=30,
    )
    data = r.json()
    if "eid" not in data:
        raise RuntimeError(f"Error al conectar con Wialon: {data}")
    return data["eid"]


def inicio_dia_chile(dia):
    """00:00 de Chile de ese dia, en hora unix (con el cambio de horario)."""
    return datetime(dia.year, dia.month, dia.day, tzinfo=ZONA_HORARIA).timestamp()


def obtener_mensajes(sid, unit_id, dia):
    """Descarga los mensajes GPS de una unidad para un dia completo en hora de
    Chile: de 00:00 a 24:00 (el dia del cambio de horario dura 23 o 25 h)."""
    siguiente = dia + timedelta(days=1)
    params = json.dumps({
        "itemId": unit_id,
        "timeFrom": int(inicio_dia_chile(dia)),
        "timeTo": int(inicio_dia_chile(siguiente)) - 1,
        "flags": 0,
        "flagsMask": 0,
        "loadCount": 0xFFFFFFFF,
    })
    # Reintentos: un corte de red con Wialon no debe botar la corrida entera.
    for intento in range(4):
        try:
            r = requests.get(
                f"{WIALON_HOST}/wialon/ajax.html",
                params={"svc": "messages/load_interval", "params": params, "sid": sid},
                timeout=60,
            )
            data = r.json()
            break
        except (requests.ConnectionError, requests.Timeout, ValueError):
            if intento == 3:
                raise
            time.sleep(15 * (intento + 1))
    return data.get("messages", [])


# ---------------------------------------------------------------------------
# Paso 1b: geocercas (cuarteles reales dibujados en Wialon)
# ---------------------------------------------------------------------------

def obtener_resource_ids(sid):
    """Busca todos los recursos/cuentas de Wialon donde puede haber geocercas."""
    params = json.dumps({
        "spec": {
            "itemsType": "avl_resource",
            "propName": "sys_name",
            "propValueMask": "*",
            "sortType": "sys_name",
        },
        "force": 1,
        "flags": 1,
        "from": 0,
        "to": 0,
    })
    r = requests.get(
        f"{WIALON_HOST}/wialon/ajax.html",
        params={"svc": "core/search_items", "params": params, "sid": sid},
        timeout=30,
    )
    data = r.json()
    return [item["id"] for item in data.get("items", [])]


def area_poligono_m2(vertices_metros):
    if len(vertices_metros) < 3:
        return 0.0
    doble_area = 0.0
    n = len(vertices_metros)
    for i in range(n):
        x1, y1 = vertices_metros[i]
        x2, y2 = vertices_metros[(i + 1) % n]
        doble_area += x1 * y2 - x2 * y1
    return abs(doble_area) / 2


def geocerca_excluida(nombre):
    return (nombre.strip().lower() in GEOCERCAS_EXCLUIDAS
            or any(p.search(nombre) for p in PATRONES_GEOCERCAS_EXCLUIDAS))


def obtener_geocercas(sid, filtrar=True):
    """
    Devuelve una lista de cuarteles reales (geocercas de tipo poligono),
    con su nombre, su contorno (lon, lat), su area real en hectareas
    (calculada por nosotros mismos a partir del contorno, en metros) y su
    rectangulo envolvente (bbox). Con filtrar=False no aplica
    cuarteles_incluidos.
    """
    geocercas = []
    for resource_id in obtener_resource_ids(sid):
        params = json.dumps({"itemId": resource_id, "flags": 0x1C})
        r = requests.get(
            f"{WIALON_HOST}/wialon/ajax.html",
            params={"svc": "resource/get_zone_data", "params": params, "sid": sid},
            timeout=30,
        )
        data = r.json()
        if not isinstance(data, list):
            continue
        for zona in data:
            if zona.get("t") != 2:
                continue  # solo poligonos (1=linea, 2=poligono, 3=circulo)
            nombre = zona.get("n", "")
            if filtrar and CUARTELES_INCLUIDOS and nombre.strip().lower() not in CUARTELES_INCLUIDOS:
                continue  # no esta en la lista de cuarteles reales de config.json
            if filtrar and geocerca_excluida(nombre):
                continue  # patio o agregado: se usa siempre el cuartel mas detallado
            puntos = zona.get("p") or []
            if len(puntos) < 3:
                continue
            contorno = [(p["x"], p["y"]) for p in puntos]
            referencia = contorno[0]
            contorno_m = [punto_a_metros(p, referencia) for p in contorno]
            area_m2 = area_poligono_m2(contorno_m)
            if area_m2 <= 0:
                continue
            geocercas.append({
                "id_wialon": f"{resource_id}-{zona.get('id')}",
                "nombre": zona.get("n", f"Geocerca {zona.get('id')}"),
                "contorno": contorno,
                "area_ha": area_m2 / 10000,
                "bbox": (min(p[0] for p in contorno), min(p[1] for p in contorno),
                         max(p[0] for p in contorno), max(p[1] for p in contorno)),
                "vertices": len(contorno),
            })

    # El nombre identifica al cuartel (memoria, reportes): los nombres
    # repetidos en Wialon se distinguen agregando su id.
    cuenta_nombres = {}
    for geo in geocercas:
        clave = geo["nombre"].strip().lower()
        cuenta_nombres[clave] = cuenta_nombres.get(clave, 0) + 1
    for geo in geocercas:
        if cuenta_nombres[geo["nombre"].strip().lower()] > 1:
            geo["nombre"] = f"{geo['nombre']} (id {geo['id_wialon']})"
    if filtrar:
        geocercas = resolver_superposiciones(geocercas)
    return geocercas


# ---------------------------------------------------------------------------
# Geocercas superpuestas (regla del usuario, 1 y 2-oct-2026)
# ---------------------------------------------------------------------------
# Despues de las exclusiones explicitas de config.json, cuando una geocerca
# grande contiene geocercas chicas: si las chicas juntas cubren al menos
# COBERTURA_CHICAS de la grande se usan las chicas; si cubren menos de
# COBERTURA_DUDOSA se usa solo la grande. Entre ambas (duda) y en las
# superposiciones parciales quedan las dos, y cada dia el tramo comun se le
# da solo a la que mejor calza con el recorrido de la maquina (nunca a dos).
FRACCION_CONTENIDA = CONFIG.get("fraccion_contenida", 0.75)
COBERTURA_CHICAS = CONFIG.get("cobertura_chicas", 0.95)
COBERTURA_DUDOSA = CONFIG.get("cobertura_dudosa", 0.85)
FRACCION_SUPERPOSICION_PARCIAL = CONFIG.get("fraccion_superposicion_parcial", 0.30)
MAXIMO_CELDAS_SUPERPOSICION = 200000
CONFLICTOS_GEOCERCAS = []  # [(nombre_a, nombre_b)] que se resuelven dia a dia
INFORME_SUPERPOSICIONES = []  # para el registro de la corrida


def analizar_superposiciones(geocercas):
    """Para cada geocerca, las mas chicas que contiene (>= FRACCION_CONTENIDA
    de su area adentro), las que se superponen en parte, y que % de la grande
    cubren las chicas que contiene (sobre una grilla)."""
    solapan = lambda a, b: not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])
    resultado = {}
    for grande in sorted(geocercas, key=lambda g: -g["area_ha"]):
        candidatas = [g for g in geocercas if g is not grande and g["area_ha"] < grande["area_ha"]
                      and solapan(g["bbox"], grande["bbox"])]
        if not candidatas:
            continue
        ref = grande["contorno"][0]
        cm = [punto_a_metros(p, ref) for p in grande["contorno"]]
        xs, ys = [p[0] for p in cm], [p[1] for p in cm]
        lado = max(1.0, math.sqrt((max(xs) - min(xs)) * (max(ys) - min(ys)) / MAXIMO_CELDAS_SUPERPOSICION))
        gx = np.arange(min(xs), max(xs), lado) + lado / 2
        gy = np.arange(min(ys), max(ys), lado) + lado / 2
        x, y = np.meshgrid(gx, gy, indexing="ij")
        mascara = dentro_poligono_np(x, y, cm)
        if not mascara.any():
            continue
        contenidas, parciales = {}, []
        for chica in candidatas:
            mc = dentro_poligono_np(x, y, [punto_a_metros(p, ref) for p in chica["contorno"]]) & mascara
            fraccion = mc.sum() * lado * lado / (chica["area_ha"] * 10000)
            if fraccion >= FRACCION_CONTENIDA:
                contenidas[chica["nombre"]] = mc
            elif fraccion >= FRACCION_SUPERPOSICION_PARCIAL:
                parciales.append(chica["nombre"])
        if contenidas or parciales:
            resultado[grande["nombre"]] = {"mascara": mascara, "contenidas": contenidas, "parciales": parciales}
    return resultado


def resolver_superposiciones(geocercas):
    """Aplica la regla de geocercas superpuestas. Devuelve las geocercas que
    se calculan y deja en CONFLICTOS_GEOCERCAS los pares que se resuelven dia a
    dia segun el recorrido."""
    huella = hashlib.md5(json.dumps(sorted((g["id_wialon"], g["nombre"], [[round(c, 6) for c in p] for p in g["contorno"]])
                                           for g in geocercas)).encode()).hexdigest()
    guardado = None
    if os.path.exists(RUTA_SUPERPOSICIONES):
        with open(RUTA_SUPERPOSICIONES, "r", encoding="utf-8") as f:
            guardado = json.load(f)
    if not guardado or guardado.get("huella") != huella:
        analisis = analizar_superposiciones(geocercas)
        area = {g["nombre"]: g["area_ha"] for g in geocercas}
        fuera, conflictos, informe = {}, set(), []
        for nombre in sorted(analisis, key=lambda n: -area[n]):
            if nombre in fuera:
                continue
            datos = analisis[nombre]
            chicas = {n: m for n, m in datos["contenidas"].items() if n not in fuera}
            for otra in datos["parciales"]:
                if otra not in fuera:
                    conflictos.add(tuple(sorted((nombre, otra))))
            if not chicas:
                continue
            union = np.zeros_like(datos["mascara"])
            for m in chicas.values():
                union |= m
            cubren = union.sum() / datos["mascara"].sum()
            if cubren >= COBERTURA_CHICAS:
                fuera[nombre] = f"sus chicas cubren {cubren * 100:.1f}%"
                decision = "se usan las chicas"
            elif cubren >= COBERTURA_DUDOSA:
                conflictos.update(tuple(sorted((nombre, n))) for n in chicas)
                decision = "duda: se decide dia a dia segun el recorrido"
            else:
                for n in chicas:
                    fuera.setdefault(n, f"dentro de {nombre} (chicas {cubren * 100:.1f}%)")
                decision = "se usa la grande"
            informe.append(f"{nombre} ({area[nombre]:.2f} ha): {len(chicas)} chicas cubren {cubren * 100:.1f}% -> {decision}")
        conflictos = sorted(c for c in conflictos if c[0] not in fuera and c[1] not in fuera)
        guardado = {"huella": huella, "fuera": fuera, "conflictos": conflictos, "informe": informe}
        os.makedirs(CARPETA_MEMORIA, exist_ok=True)
        with open(RUTA_SUPERPOSICIONES, "w", encoding="utf-8") as f:
            json.dump(guardado, f, ensure_ascii=False, indent=1)
    CONFLICTOS_GEOCERCAS[:] = [tuple(c) for c in guardado["conflictos"]]
    INFORME_SUPERPOSICIONES[:] = guardado["informe"] + [f"no se calcula {n}: {m}" for n, m in sorted(guardado["fuera"].items())]
    return [g for g in geocercas if g["nombre"] not in guardado["fuera"]]


def largo_recorrido_m(puntos):
    """Metros recorridos (sin unir una visita con la siguiente)."""
    return sum(math.hypot(*punto_a_metros(b["punto"], a["punto"]))
               for a, b in zip(puntos, puntos[1:]) if not b.get("corte"))


def resolver_conflictos_del_dia(por_geocerca, geocercas_por_nombre):
    """En los pares de CONFLICTOS_GEOCERCAS recorridos el mismo dia por la
    misma maquina, el tramo comun queda solo en la geocerca donde la maquina
    recorrio mas (la que mejor calza con el recorrido); a la otra se le quitan
    los puntos que caen dentro de la ganadora."""
    for a, b in CONFLICTOS_GEOCERCAS:
        if a not in por_geocerca or b not in por_geocerca:
            continue
        ganadora, perdedora = (a, b) if largo_recorrido_m(por_geocerca[a]) >= largo_recorrido_m(por_geocerca[b]) else (b, a)
        poligono = geocercas_por_nombre[ganadora]["contorno"]
        quedan, cortar = [], True
        for p in por_geocerca[perdedora]:
            if punto_en_poligono(p["punto"], poligono):
                cortar = True
                continue
            if cortar and not p.get("corte"):
                p = {**p, "corte": True, "origen": p.get("origen", id(p))}
            cortar = False
            quedan.append(p)
        if len(quedan) >= MINIMO_PUNTOS_EN_GEOCERCA:
            por_geocerca[perdedora] = quedan
        else:
            del por_geocerca[perdedora]
    return por_geocerca


GRADOS_CUBETA_INDICE = 0.005  # ~500 m


def indice_geocercas(geocercas):
    """Indice espacial simple: cubeta (lon, lat) -> geocercas cuyo bbox la
    toca. Evita comparar cada punto GPS contra todas las geocercas."""
    indice = {}
    for geo in geocercas:
        x1, y1, x2, y2 = geo["bbox"]
        for i in range(int(math.floor(x1 / GRADOS_CUBETA_INDICE)), int(math.floor(x2 / GRADOS_CUBETA_INDICE)) + 1):
            for j in range(int(math.floor(y1 / GRADOS_CUBETA_INDICE)), int(math.floor(y2 / GRADOS_CUBETA_INDICE)) + 1):
                indice.setdefault((i, j), []).append(geo)
    return indice


MARGEN_CRUCE_GRADOS = 0.001  # ~100 m: tramos que cruzan una geocerca cercana


def repartir_puntos_por_geocerca(puntos, indice):
    """
    Devuelve {nombre_geocerca: [puntos]} con el recorrido de la maquina dentro
    de cada geocerca. Ademas de los puntos que caen dentro, el tramo entre dos
    puntos seguidos se corta en el limite: se agregan los puntos de entrada y
    de salida (hora interpolada). Con un GPS que reporta cada minuto, una
    pasada que cruza un cuartel chico puede no dejar ningun punto adentro.
    Cada visita a la geocerca empieza con un punto marcado "corte", para que
    la salida no se una con la siguiente entrada.
    """
    if not puntos:
        return {}
    lon = np.array([p["punto"][0] for p in puntos])
    lat = np.array([p["punto"][1] for p in puntos])
    candidatas = {}
    for x, y in zip(lon, lat):
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                clave = (int(math.floor(x / GRADOS_CUBETA_INDICE)) + di, int(math.floor(y / GRADOS_CUBETA_INDICE)) + dj)
                for geo in indice.get(clave, ()):
                    candidatas[geo["nombre"]] = geo
    por_geocerca = {}
    for geo in candidatas.values():
        x1, y1, x2, y2 = geo["bbox"]
        cerca = ((lon >= x1 - MARGEN_CRUCE_GRADOS) & (lon <= x2 + MARGEN_CRUCE_GRADOS)
                 & (lat >= y1 - MARGEN_CRUCE_GRADOS) & (lat <= y2 + MARGEN_CRUCE_GRADOS))
        if not cerca.any():
            continue
        recorrido = recorrido_en_poligono(puntos, lon, lat, cerca, geo["contorno"], geo["bbox"])
        if recorrido:
            por_geocerca[geo["nombre"]] = recorrido
    return por_geocerca


def recorrido_en_poligono(puntos, lon, lat, cerca, poligono, bbox):
    """Puntos del recorrido dentro del poligono, con los cruces del limite
    (ver repartir_puntos_por_geocerca)."""
    dentro = np.zeros(len(puntos), dtype=bool)
    dentro[cerca] = dentro_poligono_np(lon[cerca], lat[cerca], poligono)
    # Tramos que pueden cruzar el limite: cambian de lado, o van por fuera
    # con su rectangulo tocando el de la geocerca.
    x0, y0, x1, y1 = lon[:-1], lat[:-1], lon[1:], lat[1:]
    toca = ((np.maximum(x0, x1) >= bbox[0]) & (np.minimum(x0, x1) <= bbox[2])
            & (np.maximum(y0, y1) >= bbox[1]) & (np.minimum(y0, y1) <= bbox[3]))
    revisar = np.nonzero((dentro[:-1] != dentro[1:]) | (~dentro[:-1] & ~dentro[1:] & toca))[0]
    cruces = {}
    if len(revisar):
        ex = np.array([p[0] for p in poligono]); ey = np.array([p[1] for p in poligono])
        fx = np.roll(ex, -1) - ex; fy = np.roll(ey, -1) - ey
        ax, ay = x0[revisar][:, None], y0[revisar][:, None]
        dx, dy = (x1 - x0)[revisar][:, None], (y1 - y0)[revisar][:, None]
        den = dx * fy - dy * fx
        with np.errstate(divide="ignore", invalid="ignore"):
            t = ((ex - ax) * fy - (ey - ay) * fx) / den
            u = ((ex - ax) * dy - (ey - ay) * dx) / den
        valido = (den != 0) & (t > 0) & (t < 1) & (u >= 0) & (u <= 1)
        for fila, k in enumerate(revisar):
            ts = np.sort(t[fila][valido[fila]])
            if len(ts):
                cruces[k] = ts
    resultado = []
    adentro = False

    def agregar(punto, nuevo):
        if nuevo:
            punto = {**punto, "corte": True, "origen": punto.get("origen", id(punto))}
        resultado.append(punto)

    for k, p in enumerate(puntos):
        if dentro[k] and not adentro:
            agregar(p, True)
        elif dentro[k]:
            agregar(p, False)
        adentro = bool(dentro[k])
        if k + 1 >= len(puntos):
            break
        t0, t1 = p.get("t"), puntos[k + 1].get("t")
        for f in cruces.get(k, ()):
            f = float(f)
            cruce = {"punto": (float(lon[k] + f * (lon[k + 1] - lon[k])), float(lat[k] + f * (lat[k + 1] - lat[k]))),
                     "t": None if t0 is None or t1 is None else t0 + f * (t1 - t0), "borde": True}
            agregar(cruce, not adentro)
            adentro = not adentro
    return resultado


def punto_en_poligono(punto, poligono):
    """Ray casting: True si el punto (lon, lat) cae dentro del poligono."""
    x, y = punto
    dentro = False
    n = len(poligono)
    j = n - 1
    for i in range(n):
        xi, yi = poligono[i]
        xj, yj = poligono[j]
        if (yi > y) != (yj > y):
            x_interseccion = (xj - xi) * (y - yi) / (yj - yi + 1e-15) + xi
            if x < x_interseccion:
                dentro = not dentro
        j = i
    return dentro


# ---------------------------------------------------------------------------
# Paso 2: separar el track en tramos usando los giros
# ---------------------------------------------------------------------------

def rumbo(p1, p2):
    """Rumbo en grados (0-360) entre dos puntos (lon, lat)."""
    lon1, lat1 = math.radians(p1[0]), math.radians(p1[1])
    lon2, lat2 = math.radians(p2[0]), math.radians(p2[1])
    dlon = lon2 - lon1
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def adelgazar_puntos(puntos, minimo_m=None):
    """Deja solo los puntos en que la maquina se movio al menos `minimo_m`
    desde el ultimo punto que quedo (quita el "baile" del GPS detenido)."""
    minimo_m = MOVIMIENTO_MINIMO_PUNTO_M if minimo_m is None else minimo_m
    if not puntos or minimo_m <= 0:
        return puntos
    quedan = [puntos[0]]
    for p in puntos[1:]:
        if math.hypot(*punto_a_metros(p["punto"], quedan[-1]["punto"])) >= minimo_m:
            quedan.append(p)
    if quedan[-1] is not puntos[-1]:
        quedan.append(puntos[-1])
    return quedan


def segmentar_pasadas(puntos, umbral_giro=UMBRAL_GIRO_GRADOS):
    """
    puntos: lista de dicts {"punto": (lon, lat), "t": timestamp}, ordenados
    por tiempo.
    Devuelve una lista de segmentos (cada uno, una lista de puntos) que
    representan tramos de rumbo estable entre dos giros.
    """
    # Cada visita a la geocerca (punto con "corte") se segmenta por separado.
    visitas = []
    for p in puntos:
        if p.get("corte") or not visitas:
            visitas.append([])
        visitas[-1].append(p)
    if len(visitas) > 1:
        return [seg for visita in visitas for seg in segmentar_pasadas(visita, umbral_giro)]
    puntos = adelgazar_puntos(puntos)
    if len(puntos) == 2:
        return [puntos]  # una pasada que cruza la geocerca sin puntos adentro
    if len(puntos) < 3:
        return []

    segmentos = []
    segmento_actual = [puntos[0]]

    for i in range(1, len(puntos) - 1):
        r1 = rumbo(puntos[i - 1]["punto"], puntos[i]["punto"])
        r2 = rumbo(puntos[i]["punto"], puntos[i + 1]["punto"])
        cambio = abs((r2 - r1 + 180) % 360 - 180)

        segmento_actual.append(puntos[i])

        if cambio > umbral_giro:
            segmentos.append(segmento_actual)
            segmento_actual = [puntos[i]]

    segmento_actual.append(puntos[-1])
    segmentos.append(segmento_actual)
    return segmentos


# ---------------------------------------------------------------------------
# Conversion a metros (aproximacion plana local, sin dependencias externas)
# ---------------------------------------------------------------------------

METROS_POR_GRADO_LAT = 110574.0


def punto_a_metros(punto_lonlat, referencia):
    lon, lat = punto_lonlat
    lon0, lat0 = referencia
    metros_por_grado_lon = 111320.0 * math.cos(math.radians(lat0))
    dx = (lon - lon0) * metros_por_grado_lon
    dy = (lat - lat0) * METROS_POR_GRADO_LAT
    return (dx, dy)


def metros_a_punto(punto_m, referencia):
    lon0, lat0 = referencia
    metros_por_grado_lon = 111320.0 * math.cos(math.radians(lat0))
    lon = lon0 + punto_m[0] / metros_por_grado_lon
    lat = lat0 + punto_m[1] / METROS_POR_GRADO_LAT
    return (lon, lat)


def velocidad_kmh_segmento(segmento, segmento_m):
    """Velocidad promedio del tramo, calculada de la distancia real y el tiempo."""
    if len(segmento) < 2:
        return 0.0
    dist_total = 0.0
    for i in range(len(segmento_m) - 1):
        dist_total += math.hypot(
            segmento_m[i + 1][0] - segmento_m[i][0],
            segmento_m[i + 1][1] - segmento_m[i][1],
        )
    t0, t1 = segmento[0].get("t"), segmento[-1].get("t")
    if not t0 or not t1 or t1 <= t0:
        return 0.0
    horas = (t1 - t0) / 3600
    return (dist_total / 1000) / horas


# ---------------------------------------------------------------------------
# Paso 3: deteccion y actualizacion de hileras
# ---------------------------------------------------------------------------

class Hilera:
    def __init__(self, id_, origen, direccion, min_proy, max_proy, intervalos=None, fechas=None,
                 primera_vez=None, paso_gps=0.0):
        self.id = id_
        self.origen = origen          # (x, y) en metros, punto de referencia
        self.direccion = direccion    # vector unitario (dx, dy)
        self.min_proy = min_proy
        self.max_proy = max_proy
        self.intervalos = intervalos or []   # pasadas [desde, hasta, fecha] (las antiguas sin fecha)
        self.fechas = set(fechas) if fechas else set()   # dias (AAAA-MM-DD) en que se toco
        self.primera_vez = primera_vez   # hora (unix, UTC) de la primera pasada
        self.paso_gps = paso_gps      # distancia tipica (m) entre puntos del GPS en sus pasadas

    def to_dict(self):
        return {
            "id": self.id, "origen": self.origen, "direccion": self.direccion,
            "min_proy": self.min_proy, "max_proy": self.max_proy,
            "intervalos": self.intervalos,
            "fechas": sorted(self.fechas),
            "primera_vez": self.primera_vez,
            "paso_gps": self.paso_gps,
        }

    @staticmethod
    def from_dict(d):
        return Hilera(d["id"], tuple(d["origen"]), tuple(d["direccion"]),
                       d["min_proy"], d["max_proy"], d.get("intervalos", []),
                       d.get("fechas", []), d.get("primera_vez"), d.get("paso_gps", 0.0))

    @property
    def largo_conocido(self):
        return self.max_proy - self.min_proy


def proyectar(punto_m, hilera):
    dx = punto_m[0] - hilera.origen[0]
    dy = punto_m[1] - hilera.origen[1]
    proy = dx * hilera.direccion[0] + dy * hilera.direccion[1]
    lateral = abs(dx * hilera.direccion[1] - dy * hilera.direccion[0])
    return proy, lateral


def asignar_o_crear_hilera(segmento_m, hileras, siguiente_id):
    p_ini, p_fin = segmento_m[0], segmento_m[-1]
    largo = math.hypot(p_fin[0] - p_ini[0], p_fin[1] - p_ini[1])
    if largo < LARGO_MINIMO_TRAMO_M:
        return None, siguiente_id  # tramo muy corto (giro, ruido): se descarta

    direccion = ((p_fin[0] - p_ini[0]) / largo, (p_fin[1] - p_ini[1]) / largo)

    mejor_hilera, mejor_dist = None, TOLERANCIA_LATERAL_M
    for h in hileras:
        cos_ang = direccion[0] * h.direccion[0] + direccion[1] * h.direccion[1]
        angulo = math.degrees(math.acos(max(-1, min(1, abs(cos_ang)))))
        if angulo > TOLERANCIA_ANGULO_GRADOS:
            continue

        proy_ini, lat_ini = proyectar(p_ini, h)
        proy_fin, lat_fin = proyectar(p_fin, h)

        proy_min_seg, proy_max_seg = min(proy_ini, proy_fin), max(proy_ini, proy_fin)
        if proy_max_seg < h.min_proy - GAP_MAXIMO_HILERA_M:
            continue
        if proy_min_seg > h.max_proy + GAP_MAXIMO_HILERA_M:
            continue

        dist_prom = (lat_ini + lat_fin) / 2
        if dist_prom < mejor_dist:
            mejor_dist, mejor_hilera = dist_prom, h

    if mejor_hilera:
        return mejor_hilera, siguiente_id

    nueva = Hilera(siguiente_id, p_ini, direccion, 0, largo)
    hileras.append(nueva)
    return nueva, siguiente_id + 1


def actualizar_hilera(hilera, segmento_m, fecha_str, hora_unix=None):
    proyecciones = [proyectar(p, hilera)[0] for p in segmento_m]
    p_min, p_max = min(proyecciones), max(proyecciones)
    hilera.min_proy = min(hilera.min_proy, p_min)
    hilera.max_proy = max(hilera.max_proy, p_max)
    hilera.intervalos.append([round(p_min, 1), round(p_max, 1), fecha_str])
    pasos = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(segmento_m, segmento_m[1:])]
    if pasos:
        hilera.paso_gps = round(max(hilera.paso_gps, statistics.median(pasos)), 1)
    hilera.fechas.add(fecha_str)
    if hora_unix is not None and (hilera.primera_vez is None or hora_unix < hilera.primera_vez):
        hilera.primera_vez = hora_unix


def procesar_puntos(puntos, referencia, hileras, descartados, fecha_str, tramos_aceptados=None):
    """Asigna los tramos del dia a hileras. Si se pasa `tramos_aceptados`, le
    agrega (hora, punto_inicio, punto_fin) de cada tramo que quedo en una
    hilera (se usa para contar las pasadas de barrido)."""
    segmentos = segmentar_pasadas(puntos)

    siguiente_id = (max((h.id for h in hileras), default=0)) + 1
    hileras_tocadas_hoy = set()

    for seg in segmentos:
        seg_m = [punto_a_metros(p["punto"], referencia) for p in seg]

        if velocidad_kmh_segmento(seg, seg_m) > VELOCIDAD_MAXIMA_TRABAJO_KMH:
            descartados.append((seg[0]["punto"], seg[-1]["punto"]))
            continue

        hilera, siguiente_id = asignar_o_crear_hilera(seg_m, hileras, siguiente_id)
        if hilera is None:
            descartados.append((seg[0]["punto"], seg[-1]["punto"]))
            continue
        actualizar_hilera(hilera, seg_m, fecha_str, seg[0].get("t"))
        hileras_tocadas_hoy.add(hilera.id)
        if tramos_aceptados is not None:
            tramos_aceptados.append((seg[0].get("t") or 0, seg[0]["punto"], seg[-1]["punto"]))

    return list(hileras_tocadas_hoy)


# ---------------------------------------------------------------------------
# Paso 6: cobertura del dia y conteo de pasadas
# ---------------------------------------------------------------------------

def detectar_trabajo_fuera(unidad, fecha_str, puntos, dentro_ids):
    """
    Zonas donde la maquina trabajo ese dia fuera de toda geocerca (y fuera
    del patio). `dentro_ids`: ids de los puntos que caen en alguna geocerca
    o en el patio. Se usa el mismo criterio de las hileras: tramos rectos a
    velocidad de trabajo, alineados y en serie (al menos 2 paralelas a menos
    de 40 m); ir y volver por un camino no cuenta. Devuelve una lista de
    alertas (dicts).
    """
    if len(puntos) < 3:
        return []
    referencia = puntos[0]["punto"]
    candidatos = []  # (segmento, hilera en metros)
    for seg in segmentar_pasadas(puntos):
        if sum(1 for p in seg if id(p) not in dentro_ids) < 0.8 * len(seg):
            continue
        seg_m = [punto_a_metros(p["punto"], referencia) for p in seg]
        if velocidad_kmh_segmento(seg, seg_m) > VELOCIDAD_MAXIMA_TRABAJO_KMH:
            continue
        (x0, y0), (x1, y1) = seg_m[0], seg_m[-1]
        largo = math.hypot(x1 - x0, y1 - y0)
        if largo < LARGO_MINIMO_TRAMO_M:
            continue
        candidatos.append((seg, Hilera(len(candidatos), (x0, y0), ((x1 - x0) / largo, (y1 - y0) / largo), 0, largo)))
    if len(candidatos) < MINIMO_PASADAS_TRABAJO:
        return []

    # Zonas: tramos cuyos puntos medios estan a menos de DISTANCIA_ZONA_TRABAJO_M.
    medios = np.array([(h.origen[0] + h.direccion[0] * h.max_proy / 2, h.origen[1] + h.direccion[1] * h.max_proy / 2)
                       for _, h in candidatos])
    zona = list(range(len(candidatos)))
    def raiz(i):
        while zona[i] != i:
            zona[i] = zona[zona[i]]
            i = zona[i]
        return i
    for i in range(len(candidatos)):
        cerca = np.nonzero(np.hypot(*(medios[i + 1:] - medios[i]).T) <= DISTANCIA_ZONA_TRABAJO_M)[0] + i + 1
        for j in cerca:
            zona[raiz(j)] = raiz(i)
    zonas = {}
    for i in range(len(candidatos)):
        zonas.setdefault(raiz(i), []).append(candidatos[i])

    alertas = []
    for miembros in zonas.values():
        cuentan, _ = filtrar_hileras_regulares([h for _, h in miembros])
        if len(cuentan) < MINIMO_PASADAS_TRABAJO:
            continue
        ids = {h.id for h in cuentan}
        segs = sorted((seg for seg, h in miembros if h.id in ids), key=lambda sg: sg[0]["t"] or 0)
        segundos, fin_anterior = 0.0, None
        for seg in segs:
            for p1, p2 in zip(seg, seg[1:]):
                dt = (p2["t"] or 0) - (p1["t"] or 0)
                if 0 < dt <= 600:  # algunos GPS mandan puntos cada varios minutos
                    d = math.hypot(*punto_a_metros(p2["punto"], p1["punto"]))
                    if d / dt * 3.6 >= VELOCIDAD_MINIMA_MOVIMIENTO_KMH:
                        segundos += dt  # solo tiempo en movimiento
            t0, t1 = seg[0]["t"] or 0, seg[-1]["t"] or 0
            if fin_anterior is not None and 0 < t0 - fin_anterior <= PAUSA_GIRO_CABECERA_S:
                segundos += t0 - fin_anterior  # giro en cabecera
            fin_anterior = t1
        largo_total = sum(h.largo_conocido for h in cuentan)
        # Lineas distintas recorridas y ancho que cubren (un camino de acceso,
        # aunque se recorra lento o varias veces, son 1 o 2 lineas y pocos metros).
        ref = hilera_referencia(cuentan)
        laterales = sorted(
            ((h.origen[0] + h.direccion[0] * h.max_proy / 2) - ref.origen[0]) * -ref.direccion[1]
            + ((h.origen[1] + h.direccion[1] * h.max_proy / 2) - ref.origen[1]) * ref.direccion[0]
            for h in cuentan)
        lineas = 1 + sum(1 for a, b in zip(laterales, laterales[1:]) if b - a >= TOLERANCIA_MISMA_HILERA_M)
        puntos_zona = [p["punto"] for seg in segs for p in seg]
        lon = sum(p[0] for p in puntos_zona) / len(puntos_zona)
        lat = sum(p[1] for p in puntos_zona) / len(puntos_zona)
        muestras = [seg[len(seg) // 2]["punto"] for seg in segs]
        paso = max(1, len(muestras) // 40)
        alertas.append({
            "fecha": fecha_str,
            "maquina": unidad["nombre"],
            "labor": labor_efectiva(unidad, fecha_str),
            "horas": round(segundos / 3600, 2),
            "pasadas": len(cuentan),
            "lineas": lineas,
            "ancho_m": round(laterales[-1] - laterales[0], 1),
            "km_h": round(largo_total / 1000 / max(1e-6, segundos / 3600), 1),
            "ha_aprox": round(largo_total * espaciado_real_m(cuentan) / 10000, 2),
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "mapa": f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}",
            "muestras": [[round(x, 6), round(y, 6)] for x, y in muestras[::paso]],
            # Pasadas que cuentan (inicio y fin de cada una) para dibujar el trabajo
            # sin geocerca en el mapa del informe (pedido del usuario 26-nov-2026).
            # No cambia horas ni hectareas.
            "trazos": [[round(seg[0]["punto"][0], 6), round(seg[0]["punto"][1], 6),
                        round(seg[-1]["punto"][0], 6), round(seg[-1]["punto"][1], 6)] for seg in segs],
        })
    return alertas


def alerta_resuelta(alerta, geocercas):
    """True si la mayoria de las pasadas de la alerta caen dentro de
    geocercas (por ejemplo, creadas despues), aunque sean varias vecinas."""
    dentro = sum(1 for lon, lat in alerta["muestras"]
                 if any(g["bbox"][0] <= lon <= g["bbox"][2] and g["bbox"][1] <= lat <= g["bbox"][3]
                        and punto_en_poligono((lon, lat), g["contorno"]) for g in geocercas))
    return dentro >= 0.5 * len(alerta["muestras"])


def tramos_por_fecha(hilera):
    """{fecha: (desde, hasta)} de lo recorrido en la hilera cada dia. Las
    pasadas guardadas antes del 7-oct-2026 no tienen fecha: si la hilera se
    trabajo un solo dia se sabe cual es; si fueron varios, None (se usa el
    largo completo, aproximado, hasta que se recalcule)."""
    tramos = {}
    for intervalo in hilera.intervalos:
        if len(intervalo) >= 3:
            fecha = intervalo[2]
        elif len(hilera.fechas) == 1:
            fecha = next(iter(hilera.fechas))
        else:
            return None
        ini, fin = tramos.get(fecha, (intervalo[0], intervalo[1]))
        tramos[fecha] = (min(ini, intervalo[0]), max(fin, intervalo[1]))
    return tramos or None


def completa_desde(hilera, contorno_m):
    """Primer dia en que la hilera, sumando lo recorrido hasta ese dia, llega
    de borde a borde (None si no llega)."""
    if not contorno_m or not hilera_llega_a_los_bordes(hilera, contorno_m):
        return None
    tramos = tramos_por_fecha(hilera)
    if tramos is None:
        return max(hilera.fechas)  # sin fecha por pasada: se toma el ultimo dia
    ini, fin = float("inf"), float("-inf")
    for fecha in sorted(tramos):
        ini, fin = min(ini, tramos[fecha][0]), max(fin, tramos[fecha][1])
        prueba = Hilera(hilera.id, hilera.origen, hilera.direccion, ini, fin)
        if hilera_llega_a_los_bordes(prueba, contorno_m):
            return fecha
    return max(tramos)


def contar_pasadas_max(intervalos):
    if not intervalos:
        return 0
    eventos = []
    for intervalo in intervalos:
        ini, fin = intervalo[0], intervalo[1]
        eventos.append((ini, 1))
        eventos.append((fin, -1))
    eventos.sort()
    conteo, maximo = 0, 0
    for _, delta in eventos:
        conteo += delta
        maximo = max(maximo, conteo)
    return maximo


def angulo_entre_hileras(h1, h2):
    """Angulo (0 a 90 grados) entre las direcciones de dos hileras."""
    cos_ang = h1.direccion[0] * h2.direccion[0] + h1.direccion[1] * h2.direccion[1]
    return math.degrees(math.acos(max(-1, min(1, abs(cos_ang)))))


def hilera_referencia(hileras):
    """
    Hilera que marca la direccion real de las hileras del cuartel: la que
    tiene mas metros de hileras alineadas con ella. No se usa simplemente la
    mas larga, porque un traslado en diagonal cruzando el cuartel puede
    quedar registrado como la "hilera" mas larga y torcer todos los calculos.
    """
    if len(hileras) == 1:
        return hileras[0]
    # Angulo de cada hilera (0-180) y metros de hileras dentro de +-tolerancia,
    # con sumas acumuladas sobre los angulos ordenados (circular en 180).
    angulos = np.array([math.degrees(math.atan2(h.direccion[1], h.direccion[0])) % 180.0 for h in hileras])
    largos = np.array([h.largo_conocido for h in hileras])
    orden = np.argsort(angulos)
    ang_ext = np.concatenate([angulos[orden] - 180.0, angulos[orden], angulos[orden] + 180.0])
    acumulado = np.concatenate([[0.0], np.cumsum(np.tile(largos[orden], 3))])
    izq = np.searchsorted(ang_ext, angulos - TOLERANCIA_ANGULO_GRADOS, side="left")
    der = np.searchsorted(ang_ext, angulos + TOLERANCIA_ANGULO_GRADOS, side="right")
    metros_alineados = acumulado[der] - acumulado[izq]
    mejor = max(range(len(hileras)), key=lambda i: (metros_alineados[i], largos[i]))
    return hileras[mejor]


def filtrar_hileras_regulares(hileras, minimo_paralelas=None):
    """
    Devuelve (hileras que cuentan, tramos que no cuentan). No cuentan:
      - los tramos cruzados respecto de la direccion del cuartel (traslados
        en diagonal, vueltas de cabecera);
      - las pasadas aisladas: sin al menos MINIMO_PARALELAS_SERIE pasadas
        paralelas de la misma maquina a menos de DISTANCIA_MAXIMA_SERIE_M
        (ej. un traslado por el borde de la geocerca).
    """
    if len(hileras) < 2:
        return [], list(hileras)
    ref = hilera_referencia(hileras)
    alineadas, descartadas = [], []
    for h in hileras:
        (alineadas if angulo_entre_hileras(h, ref) <= TOLERANCIA_ANGULO_GRADOS else descartadas).append(h)
    if not alineadas:
        return [], descartadas

    # Posicion de cada pasada respecto de la direccion del cuartel: lateral
    # (centro) y tramo a lo largo. Se ordenan por posicion lateral y cada una
    # se compara solo con las cercanas.
    origen = np.array([h.origen for h in alineadas])
    direccion = np.array([h.direccion for h in alineadas])
    ini = origen + direccion * np.array([h.min_proy for h in alineadas])[:, None]
    fin = origen + direccion * np.array([h.max_proy for h in alineadas])[:, None]
    base = np.array(ref.origen)
    eje = np.array(ref.direccion)
    normal = np.array([-eje[1], eje[0]])
    lateral = (((ini + fin) / 2) - base) @ normal
    desde_a = np.minimum((ini - base) @ eje, (fin - base) @ eje)
    hasta_a = np.maximum((ini - base) @ eje, (fin - base) @ eje)
    orden = np.argsort(lateral)
    lat_o, desde_o, hasta_o = lateral[orden], desde_a[orden], hasta_a[orden]
    izq = np.searchsorted(lat_o, lat_o - DISTANCIA_MAXIMA_SERIE_M, side="left")
    der = np.searchsorted(lat_o, lat_o + DISTANCIA_MAXIMA_SERIE_M, side="right")
    cuenta_ordenada = np.zeros(len(alineadas), dtype=bool)
    for k in range(len(alineadas)):
        v = slice(izq[k], der[k])
        distancia = np.abs(lat_o[v] - lat_o[k])
        solape = np.minimum(hasta_o[v], hasta_o[k]) - np.maximum(desde_o[v], desde_o[k])
        paralelas = (distancia >= TOLERANCIA_MISMA_HILERA_M) & (solape > 0)
        cuenta_ordenada[k] = int(paralelas.sum()) >= (minimo_paralelas or MINIMO_PARALELAS_SERIE)
    cuenta = np.zeros(len(alineadas), dtype=bool)
    cuenta[orden] = cuenta_ordenada
    cuentan = [h for h, c in zip(alineadas, cuenta) if c]
    descartadas += [h for h, c in zip(alineadas, cuenta) if not c]
    return cuentan, descartadas


def espaciado_real_m(hileras_alineadas):
    """
    Espaciado entre hileras fisicas vecinas (mediana). Antes se agrupan las
    pasadas a menos de TOLERANCIA_MISMA_HILERA_M, que son la misma hilera
    partida por el GPS; si no, el espaciado sale mucho menor que el real.
    """
    if len(hileras_alineadas) < MINIMO_HILERAS_ESPACIADO:
        return ESPACIADO_HILERAS_DEFECTO_M
    ref = hilera_referencia(hileras_alineadas)
    posiciones = sorted(
        (h.origen[0] - ref.origen[0]) * (-ref.direccion[1]) + (h.origen[1] - ref.origen[1]) * ref.direccion[0]
        for h in hileras_alineadas
    )
    grupos = [[posiciones[0]]]
    for pos in posiciones[1:]:
        if pos - grupos[-1][-1] < TOLERANCIA_MISMA_HILERA_M:
            grupos[-1].append(pos)
        else:
            grupos.append([pos])
    centros = [statistics.mean(g) for g in grupos]
    gaps = [b - a for a, b in zip(centros, centros[1:])]
    medido = statistics.median(gaps) if gaps else ESPACIADO_HILERAS_DEFECTO_M
    return min(ESPACIADO_MAXIMO_M, max(ESPACIADO_MINIMO_M, medido))


def tramo_geocerca_en_hilera(hilera, contorno_m):
    """
    Devuelve (ini, fin), en la misma escala que min_proy/max_proy, del tramo
    de la recta de la hilera que queda dentro de la geocerca, en la posicion
    de ESA hilera. Como el contorno no siempre es rectangular, cada hilera
    tiene su propio largo real. Devuelve None si no se puede calcular.
    """
    cruces = []
    n = len(contorno_m)
    for i in range(n):
        a, b = contorno_m[i], contorno_m[(i + 1) % n]
        lat_a = (a[0] - hilera.origen[0]) * hilera.direccion[1] - (a[1] - hilera.origen[1]) * hilera.direccion[0]
        lat_b = (b[0] - hilera.origen[0]) * hilera.direccion[1] - (b[1] - hilera.origen[1]) * hilera.direccion[0]
        if (lat_a > 0) != (lat_b > 0):
            t = lat_a / (lat_a - lat_b)
            proy_a, proy_b = proyectar(a, hilera)[0], proyectar(b, hilera)[0]
            cruces.append(proy_a + t * (proy_b - proy_a))
    cruces.sort()
    tramos = [(cruces[i], cruces[i + 1]) for i in range(0, len(cruces) - 1, 2)]
    if not tramos:
        return None

    centro = (hilera.min_proy + hilera.max_proy) / 2
    return min(tramos, key=lambda t: 0 if t[0] <= centro <= t[1] else min(abs(centro - t[0]), abs(centro - t[1])))


def hilera_llega_a_los_bordes(hilera, contorno_m):
    """True si la hilera se recorrio de borde a borde de la geocerca (en su
    propia posicion), con la tolerancia de cabecera."""
    tramo = tramo_geocerca_en_hilera(hilera, contorno_m)
    if tramo is None:
        return False
    return (
        hilera.min_proy - tramo[0] <= TOLERANCIA_CABECERA_M
        and tramo[1] - hilera.max_proy <= TOLERANCIA_CABECERA_M
    )


# ---------------------------------------------------------------------------
# Paso 7: cobertura sobre una grilla de celdas
# ---------------------------------------------------------------------------

_grillas = {}


def dentro_poligono_np(x, y, poligono):
    """Version vectorizada de punto_en_poligono para arreglos x, y."""
    dentro = np.zeros(x.shape, dtype=bool)
    n = len(poligono)
    j = n - 1
    for i in range(n):
        xi, yi = poligono[i]
        xj, yj = poligono[j]
        cruza = (yi > y) != (yj > y)
        x_interseccion = (xj - xi) * (y - yi) / (yj - yi + 1e-15) + xi
        dentro ^= cruza & (x < x_interseccion)
        j = i
    return dentro


def grilla_geocerca(geo):
    """
    Grilla de celdas cuadradas sobre la geocerca, en metros respecto del
    primer punto de su contorno. Devuelve un dict con: referencia, lado
    (m), i0/j0 (indice de la primera celda), mascara (celdas dentro de la
    geocerca) y n_celdas. La celda es de TAMANO_CELDA_M, o mas grande en
    geocercas enormes para no pasar de MAXIMO_CELDAS_GRILLA. Se calcula una
    vez por geocerca.
    """
    if geo["nombre"] not in _grillas:
        referencia = geo["contorno"][0]
        contorno_m = [punto_a_metros(p, referencia) for p in geo["contorno"]]
        xs = [p[0] for p in contorno_m]
        ys = [p[1] for p in contorno_m]
        area_bbox = (max(xs) - min(xs)) * (max(ys) - min(ys))
        lado = max(TAMANO_CELDA_M, math.sqrt(area_bbox / MAXIMO_CELDAS_GRILLA))
        i0, i1 = int(math.floor(min(xs) / lado)), int(math.ceil(max(xs) / lado))
        j0, j1 = int(math.floor(min(ys) / lado)), int(math.ceil(max(ys) / lado))
        ci = (np.arange(i0, i1 + 1) + 0.5) * lado
        cj = (np.arange(j0, j1 + 1) + 0.5) * lado
        cx, cy = np.meshgrid(ci, cj, indexing="ij")
        mascara = dentro_poligono_np(cx, cy, contorno_m)
        # Celdas a menos de FRANJA_BORDE_M del limite.
        distancia = np.full(cx.shape, np.inf)
        for k in range(len(contorno_m)):
            (ax, ay), (bx, by) = contorno_m[k], contorno_m[(k + 1) % len(contorno_m)]
            dx, dy = bx - ax, by - ay
            t = np.clip(((cx - ax) * dx + (cy - ay) * dy) / max(dx * dx + dy * dy, 1e-9), 0, 1)
            distancia = np.minimum(distancia, np.hypot(cx - ax - t * dx, cy - ay - t * dy))
        _grillas[geo["nombre"]] = {
            "referencia": referencia, "lado": lado, "i0": i0, "j0": j0,
            "mascara": mascara, "n_celdas": int(mascara.sum()),
            "franja_borde": mascara & (distancia <= FRANJA_BORDE_M),
            "distancia_borde": distancia.astype(np.float32),
        }
    return _grillas[geo["nombre"]]


def extremos_en_grilla(hilera, referencia, geo):
    """Extremos de la hilera en metros de la grilla de la geocerca, alargados
    hasta el borde en los extremos que llegan a la cabecera. Con un GPS que
    reporta poco, el ultimo tramo de la hilera puede quedar entre dos puntos:
    la tolerancia es al menos la distancia tipica entre puntos."""
    grilla = grilla_geocerca(geo)
    contorno_m = [punto_a_metros(p, referencia) for p in geo["contorno"]]
    ini, fin = hilera.min_proy, hilera.max_proy
    tolerancia = max(TOLERANCIA_CABECERA_M, hilera.paso_gps)
    tramo = tramo_geocerca_en_hilera(hilera, contorno_m)
    if tramo is not None:
        if ini - tramo[0] <= tolerancia:
            ini = min(ini, tramo[0])
        if tramo[1] - fin <= tolerancia:
            fin = max(fin, tramo[1])

    def a_grilla(proy):
        punto = (hilera.origen[0] + hilera.direccion[0] * proy, hilera.origen[1] + hilera.direccion[1] * proy)
        return punto_a_metros(metros_a_punto(punto, referencia), grilla["referencia"])

    return a_grilla(ini), a_grilla(fin)


def marcar_rectangulo(geo, a, b, ancho_m, marcadas):
    """Marca las celdas del rectangulo de eje a-b (metros de la grilla) y
    ancho `ancho_m` centrado en ese eje."""
    grilla = grilla_geocerca(geo)
    lado = grilla["lado"]
    largo = math.hypot(b[0] - a[0], b[1] - a[1])
    if largo < 0.5:
        return
    ux, uy = (b[0] - a[0]) / largo, (b[1] - a[1]) / largo
    paso = lado / 2
    t = np.linspace(0.0, largo, int(largo / paso) + 2)
    d = np.linspace(-ancho_m / 2, ancho_m / 2, int(ancho_m / paso) + 2)
    tt, dd = np.meshgrid(t, d, indexing="ij")
    ii = np.floor((a[0] + ux * tt - uy * dd) / lado).astype(np.int64) - grilla["i0"]
    jj = np.floor((a[1] + uy * tt + ux * dd) / lado).astype(np.int64) - grilla["j0"]
    validas = (ii >= 0) & (ii < marcadas.shape[0]) & (jj >= 0) & (jj < marcadas.shape[1])
    marcadas[ii[validas], jj[validas]] = True


def marcar_cuadrilatero(geo, a1, b1, a2, b2, marcadas):
    """Marca el cuadrilatero entre el tramo a1-b1 y el tramo a2-b2 (metros de
    la grilla): interpolando entre los extremos de ambas pasadas."""
    grilla = grilla_geocerca(geo)
    paso = grilla["lado"] / 2
    largo = max(math.hypot(b1[0] - a1[0], b1[1] - a1[1]), math.hypot(b2[0] - a2[0], b2[1] - a2[1]))
    ancho = max(math.hypot(a2[0] - a1[0], a2[1] - a1[1]), math.hypot(b2[0] - b1[0], b2[1] - b1[1]))
    t = np.linspace(0.0, 1.0, int(largo / paso) + 2)[:, None]
    u = np.linspace(0.0, 1.0, int(ancho / paso) + 2)[None, :]
    x = (1 - u) * (a1[0] + t * (b1[0] - a1[0])) + u * (a2[0] + t * (b2[0] - a2[0]))
    y = (1 - u) * (a1[1] + t * (b1[1] - a1[1])) + u * (a2[1] + t * (b2[1] - a2[1]))
    ii = np.floor(x / grilla["lado"]).astype(np.int64) - grilla["i0"]
    jj = np.floor(y / grilla["lado"]).astype(np.int64) - grilla["j0"]
    validas = (ii >= 0) & (ii < marcadas.shape[0]) & (jj >= 0) & (jj < marcadas.shape[1])
    marcadas[ii[validas], jj[validas]] = True


def marcar_franja_hilera(hilera, referencia, geo, ancho_m, marcadas):
    """Marca (en el arreglo `marcadas`) las celdas de la franja de `ancho_m`
    alrededor de la hilera, alargada hasta el borde de la geocerca en los
    extremos que llegan a la cabecera (TOLERANCIA_CABECERA_M)."""
    a, b = extremos_en_grilla(hilera, referencia, geo)
    marcar_rectangulo(geo, a, b, ancho_m, marcadas)


def es_pasada_de_contorno(hilera, contorno_m):
    """True si la pasada va pegada al limite de la geocerca (a menos de
    DISTANCIA_CONTORNO_M) y paralela a el: recorrer el contorno no es trabajo."""
    puntos = [(hilera.origen[0] + hilera.direccion[0] * p, hilera.origen[1] + hilera.direccion[1] * p)
              for p in np.linspace(hilera.min_proy, hilera.max_proy, 5)]
    cerca = 0
    for px, py in puntos:
        mejor, paralelo = float("inf"), False
        for k in range(len(contorno_m)):
            (ax, ay), (bx, by) = contorno_m[k], contorno_m[(k + 1) % len(contorno_m)]
            dx, dy = bx - ax, by - ay
            largo2 = dx * dx + dy * dy
            if largo2 < 1e-6:
                continue
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / largo2))
            dist = math.hypot(px - ax - t * dx, py - ay - t * dy)
            if dist < mejor:
                coseno = abs(dx * hilera.direccion[0] + dy * hilera.direccion[1]) / math.sqrt(largo2)
                mejor, paralelo = dist, coseno >= math.cos(math.radians(TOLERANCIA_ANGULO_GRADOS))
        cerca += mejor <= DISTANCIA_CONTORNO_M and paralelo
    return cerca >= 4


def lineas_de_pasadas(geo, referencia, alineadas, direccion):
    """Agrupa las pasadas en lineas: posicion lateral respecto de `direccion`
    y tramo a lo largo (metros de la grilla). A menos de 1,5 m es la misma
    linea (pasar 2 veces por la misma hilera, o una pasada cortada por un
    salto del GPS): se juntan en una sola, con el largo de ambas."""
    ux, uy = direccion
    lineas = []
    for h in alineadas:
        a, b = extremos_en_grilla(h, referencia, geo)
        lateral = ((a[0] + b[0]) / 2) * -uy + ((a[1] + b[1]) / 2) * ux
        largo_a, largo_b = a[0] * ux + a[1] * uy, b[0] * ux + b[1] * uy
        lineas.append([lateral, min(largo_a, largo_b), max(largo_a, largo_b)])
    lineas.sort()
    agrupadas = []
    for lat, desde, hasta in lineas:
        if agrupadas and lat - agrupadas[-1][0] < TOLERANCIA_MISMA_HILERA_M:
            ultima = agrupadas[-1]
            ultima[1], ultima[2] = min(ultima[1], desde), max(ultima[2], hasta)
        else:
            agrupadas.append([lat, desde, hasta])
    return agrupadas


def separacion_tipica(laterales):
    """Mediana de las separaciones entre lineas vecinas (None si hay menos de 3)."""
    if len(laterales) < 3:
        return None
    return float(statistics.median(b - a for a, b in zip(laterales, laterales[1:])))


def rellenar_patron(geo, referencia, alineadas, marcadas, separacion_vecinas=None, labor=None, nombre_maquina=None):
    """
    Patron ancho: si la separacion tipica de la maquina en esta geocerca (o,
    con pocas pasadas, la de ese dia en las geocercas vecinas) es de al
    menos SEPARACION_PATRON_ANCHO_M, se marcan como trabajados los huecos
    entre la primera y la ultima pasada, aunque la separacion varie (hasta
    HUECO_MAXIMO_PATRON_ANCHO_M). Con hileras pegadas no se rellena nada.
    Devuelve la separacion tipica usada (o None).
    """
    if len(alineadas) < 2:
        return None
    direccion = hilera_referencia(alineadas).direccion
    ux, uy = direccion
    lineas = lineas_de_pasadas(geo, referencia, alineadas, direccion)
    separacion = separacion_tipica([l[0] for l in lineas])
    if len(lineas) >= LINEAS_PATRON_CLARO:
        # Patron claro: se guarda como referencia para los cuarteles del campo.
        if labor and nombre_maquina:
            ESTILOS_CAMPO[f"{raiz_campo(geo['nombre'])}||{labor}||{geo['nombre']}||{nombre_maquina}"] = round(separacion, 1)
    else:
        # Pocas pasadas: si la separacion propia calza (+-COINCIDENCIA_PATRON_DIA)
        # con la de la maquina ese dia en las geocercas vecinas, el patron es
        # claro y se usa el propio; si no, el del campo, o el de ese dia.
        calza = (separacion is not None and separacion_vecinas
                 and abs(separacion - separacion_vecinas) <= COINCIDENCIA_PATRON_DIA * separacion_vecinas)
        if not calza:
            referencia_campo = separacion_campo(geo["nombre"], labor) if labor else None
            separacion = referencia_campo or separacion_vecinas or separacion
    if separacion is None or separacion < SEPARACION_PATRON_ANCHO_M:
        # Hileras pegadas: un hueco es trabajo pendiente, salvo que el GPS sea
        # espaciado y el patron regular (hasta HILERAS_HUECO_GPS_ESPACIADO hileras).
        if len(lineas) >= MINIMO_LINEAS_PATRON_REGULAR and gps_espaciado(nombre_maquina, alineadas):
            hueco = (HILERAS_HUECO_GPS_ESPACIADO + 1) * espaciado_real_m(alineadas)
            rellenar_por_tramos(geo, tramos_a_lo_largo(geo, referencia, alineadas, direccion),
                                hueco, direccion, marcadas)
        return separacion
    punto = lambda largo, lat: (largo * ux - lat * uy, largo * uy + lat * ux)
    for (lat1, d1, h1), (lat2, d2, h2) in zip(lineas, lineas[1:]):
        if lat2 - lat1 > HUECO_MAXIMO_PATRON_ANCHO_M or min(h1, h2) <= max(d1, d2):
            continue  # hueco demasiado grande, o pasadas que no se enfrentan
        # Trapecio entre los extremos reales de ambas pasadas (sigue el largo
        # de cada hilera, ej. contra un borde en diagonal).
        marcar_cuadrilatero(geo, punto(d1, lat1), punto(h1, lat1), punto(d2, lat2), punto(h2, lat2), marcadas)
    # Por tramos a lo largo: entre dos pasadas que pasan por el mismo tramo se
    # rellena el hueco aunque entre ellas haya pasadas cortas (GPS que reporta
    # cada minuto corta las pasadas en pedazos).
    rellenar_por_tramos(geo, tramos_a_lo_largo(geo, referencia, alineadas, direccion),
                        HUECO_MAXIMO_PATRON_ANCHO_M, direccion, marcadas)
    return separacion


def tramos_a_lo_largo(geo, referencia, alineadas, direccion):
    """Cada pasada como (desde, lateral_desde, hasta, lateral_hasta) en los
    ejes de `direccion` (metros de la grilla): con su posicion real en cada
    extremo, porque no todas son paralelas."""
    ux, uy = direccion
    tramos = []
    for h in alineadas:
        a, b = extremos_en_grilla(h, referencia, geo)
        (sa, la), (sb, lb) = sorted(((p[0] * ux + p[1] * uy, p[0] * -uy + p[1] * ux) for p in (a, b)))
        if sb - sa > 1:
            tramos.append((sa, la, sb, lb))
    return tramos


def rellenar_por_tramos(geo, tramos, hueco_maximo, direccion, marcadas):
    """Por tramos a lo largo de las hileras: entre dos pasadas vecinas que
    pasan por el mismo tramo se marca el hueco si mide hasta `hueco_maximo`,
    aunque en otros tramos haya pasadas cortas entre ellas (un GPS que reporta
    poco, o que salta, corta las pasadas en pedazos)."""
    ux, uy = direccion
    punto = lambda largo, lat: (largo * ux - lat * uy, largo * uy + lat * ux)
    lateral_en = lambda t, s: t[1] + (t[3] - t[1]) * (s - t[0]) / (t[2] - t[0])
    cortes = sorted({t[0] for t in tramos} | {t[2] for t in tramos})
    for s1, s2 in zip(cortes, cortes[1:]):
        presentes = sorted((lateral_en(t, s1), lateral_en(t, s2)) for t in tramos if t[0] <= s1 and t[2] >= s2)
        for (a1, a2), (b1, b2) in zip(presentes, presentes[1:]):
            if max(b1 - a1, b2 - a2) <= hueco_maximo:
                marcar_cuadrilatero(geo, punto(s1, a1), punto(s2, a2), punto(s1, b1), punto(s2, b2), marcadas)


def separacion_del_dia(puntos_por_geocerca):
    """Separacion tipica de una maquina en un dia, juntando las separaciones
    entre pasadas vecinas de todas las geocercas que recorrio."""
    separaciones = []
    for puntos_geo in puntos_por_geocerca:
        if len(puntos_geo) < 3:
            continue
        referencia = puntos_geo[0]["punto"]
        hileras = []
        for seg in segmentar_pasadas(puntos_geo):
            (x0, y0), (x1, y1) = punto_a_metros(seg[0]["punto"], referencia), punto_a_metros(seg[-1]["punto"], referencia)
            largo = math.hypot(x1 - x0, y1 - y0)
            if largo >= 20:
                hileras.append(Hilera(0, (x0, y0), ((x1 - x0) / largo, (y1 - y0) / largo), 0, largo))
        alineadas, _ = filtrar_hileras_regulares(hileras)
        if len(alineadas) < 2:
            continue
        ux, uy = hilera_referencia(alineadas).direccion
        laterales = sorted((h.origen[0] + h.direccion[0] * h.max_proy / 2) * -uy
                           + (h.origen[1] + h.direccion[1] * h.max_proy / 2) * ux for h in alineadas)
        distintas = [laterales[0]]
        for x in laterales[1:]:
            if x - distintas[-1] >= TOLERANCIA_MISMA_HILERA_M:
                distintas.append(x)
        separaciones += [b - a for a, b in zip(distintas, distintas[1:])]
    return float(statistics.median(separaciones)) if separaciones else None


def gps_espaciado(nombre_maquina, hileras):
    """True si el GPS de la maquina reporta cada INTERVALO_GPS_ESPACIADO_S
    segundos o mas (mediana de los dias de esas hileras). Sin ese dato, por la
    distancia tipica entre puntos."""
    valores = [INTERVALOS_GPS[f"{nombre_maquina}||{f}"] for f in sorted({f for h in hileras for f in h.fechas})
               if f"{nombre_maquina}||{f}" in INTERVALOS_GPS]
    if valores:
        return statistics.median(valores) >= INTERVALO_GPS_ESPACIADO_S
    return statistics.median(h.paso_gps for h in hileras) >= PASO_GPS_ESPACIADO_M


def raiz_campo(nombre_geocerca):
    """Raiz del nombre del cuartel (el campo): sin tildes, en minusculas y
    sin el numero ni lo que viene despues. "El Volcan 14" -> "el volcan",
    "BALLERINA_N15_JP" -> "ballerina"."""
    texto = unicodedata.normalize("NFKD", nombre_geocerca).encode("ascii", "ignore").decode().lower()
    palabras = []
    for palabra in re.split(r"[\s_]+", texto):
        if re.search(r"\d", palabra):
            break
        palabras.append(palabra)
    return " ".join(palabras).strip() or texto.strip()


def separacion_campo(nombre_geocerca, labor):
    """Separacion tipica de la labor en los cuarteles del mismo campo donde
    el patron se ve claro (mediana), o None."""
    prefijo = f"{raiz_campo(nombre_geocerca)}||{labor}||"
    valores = [v for k, v in ESTILOS_CAMPO_REFERENCIA.items() if k.startswith(prefijo)]
    return float(statistics.median(valores)) if valores else None


def separacion_vecinas_de(nombre_maquina, hileras):
    """Separacion tipica de la maquina en los dias en que trabajo estas hileras."""
    valores = [ESTILOS[f"{nombre_maquina}||{f}"] for f in sorted({f for h in hileras for f in h.fechas})
               if f"{nombre_maquina}||{f}" in ESTILOS]
    return float(statistics.median(valores)) if valores else None


def solo_paso_por_el_borde(geo, referencia, alineadas):
    """True si la maquina tiene pocas pasadas en el cuartel y todas pegadas al
    limite: solo paso por el borde, no trabajo ahi."""
    if not alineadas or len(alineadas) >= MAXIMO_PASADAS_SOLO_BORDE:
        return False
    grilla = grilla_geocerca(geo)
    distancia = grilla["distancia_borde"]
    profundidad = float(distancia[grilla["mascara"]].max()) if grilla["mascara"].any() else 0.0
    umbral = min(DISTANCIA_SOLO_BORDE_M, profundidad * FRACCION_PROFUNDIDAD_SOLO_BORDE)
    for h in alineadas:
        a, b = extremos_en_grilla(h, referencia, geo)
        medio = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        i = int(math.floor(medio[0] / grilla["lado"])) - grilla["i0"]
        j = int(math.floor(medio[1] / grilla["lado"])) - grilla["j0"]
        if not (0 <= i < distancia.shape[0] and 0 <= j < distancia.shape[1]):
            continue
        if distancia[i, j] > umbral:
            return False
    return True


def marcar_trabajo_maquina(geo, referencia, hileras, labor=None, separacion_vecinas=None, nombre_maquina=None):
    """Celdas marcadas por las hileras de UNA maquina (sin rellenar) y su
    espaciado entre hileras. En poda y picado se aplica el patron de trabajo.
    Devuelve (arreglo, espaciado_m) o None."""
    if referencia is None or not hileras:
        return None
    grilla = grilla_geocerca(geo)
    contorno_m = [punto_a_metros(p, referencia) for p in geo["contorno"]]
    # En poda y picado basta una pasada paralela vecina: en un patron ancho la
    # pasada del extremo tiene solo una vecina cerca.
    alineadas, _ = filtrar_hileras_regulares([h for h in hileras if not es_pasada_de_contorno(h, contorno_m)],
                                             1 if labor in LABORES_CON_PATRON else None)
    if solo_paso_por_el_borde(geo, referencia, alineadas):
        return None
    espaciado = espaciado_real_m(alineadas)
    marcadas = np.zeros(grilla["mascara"].shape, dtype=bool)
    for h in alineadas:
        marcar_franja_hilera(h, referencia, geo, espaciado, marcadas)
    if labor in LABORES_CON_PATRON:
        separacion = rellenar_patron(geo, referencia, alineadas, marcadas, separacion_vecinas, labor, nombre_maquina)
        if separacion is not None and separacion >= SEPARACION_PATRON_ANCHO_M:
            # Patron ancho: la franja entre la ultima pasada y el limite cuenta
            # solo si ahi no cabe otra pasada del patron (mas angosta que la
            # separacion, medida desde el centro de la pasada).
            marcadas |= franja_sin_espacio_para_otra_pasada(
                grilla, marcadas, min(separacion, HUECO_MAXIMO_PATRON_ANCHO_M) - espaciado / 2)
    return marcadas & grilla["mascara"], espaciado


def franja_sin_espacio_para_otra_pasada(grilla, marcadas, ancho_maximo_m):
    """Celdas entre el trabajo marcado y el limite de la geocerca donde la
    distancia al trabajo mas la distancia al limite es menor que
    `ancho_maximo_m`: la franja que queda es mas angosta que una pasada mas."""
    lado = grilla["lado"]
    resultado = np.zeros_like(marcadas)
    if ancho_maximo_m <= 0 or not marcadas.any():
        return resultado
    libres = grilla["mascara"] & ~marcadas
    alcance = marcadas.copy()
    for paso in range(1, int(math.ceil(ancho_maximo_m / lado)) + 1):
        # Cuadrado y cruz alternados: distancia octogonal (aprox. euclidiana).
        if paso % 2:
            alcance = dilatar_cuadrado(alcance, 1)
        else:
            cruz = alcance.copy()
            cruz[1:, :] |= alcance[:-1, :]
            cruz[:-1, :] |= alcance[1:, :]
            cruz[:, 1:] |= alcance[:, :-1]
            cruz[:, :-1] |= alcance[:, 1:]
            alcance = cruz
        resultado |= alcance & libres & (paso * lado + grilla["distancia_borde"] < ancho_maximo_m)
    return resultado


def dilatar_cuadrado(arreglo, radio):
    """Dilatacion rapida con un cuadrado de lado 2*radio+1 (sumas acumuladas)."""
    if radio < 1:
        return arreglo.copy()
    resultado = arreglo
    for eje in (0, 1):
        n = resultado.shape[eje]
        acumulada = np.cumsum(np.pad(resultado.astype(np.int32), [(1, 0) if e == eje else (0, 0) for e in (0, 1)]), axis=eje)
        hasta = np.clip(np.arange(n) + radio + 1, 0, n)
        desde = np.clip(np.arange(n) - radio, 0, n)
        if eje == 0:
            resultado = (acumulada[hasta, :] - acumulada[desde, :]) > 0
        else:
            resultado = (acumulada[:, hasta] - acumulada[:, desde]) > 0
    return resultado


def desplazados(arreglo, radio, relleno):
    """Genera el arreglo desplazado en cada offset de un disco de `radio`."""
    ancho, alto = arreglo.shape
    ampliado = np.pad(arreglo, radio, constant_values=relleno)
    for di in range(-radio, radio + 1):
        for dj in range(-radio, radio + 1):
            if di * di + dj * dj <= radio * radio:
                yield ampliado[radio + di:radio + di + ancho, radio + dj:radio + dj + alto]


def rellenar_franjas_angostas(marcadas, mascara, radio_celdas):
    """Cierre morfologico: rellena las franjas sin marcar de menos de
    2 x radio (entre hileras no del todo paralelas, o contra el borde). Un
    hueco mas ancho, como una hilera saltada entera, queda sin rellenar."""
    if radio_celdas < 1 or not marcadas.any():
        return marcadas & mascara
    dilatadas = np.zeros_like(marcadas)
    for vecino in desplazados(marcadas, radio_celdas, False):
        dilatadas |= vecino
    # Fuera de la geocerca cuenta como marcado, para que el borde no se "coma".
    base = dilatadas | ~mascara
    cerradas = np.ones_like(marcadas)
    for vecino in desplazados(base, radio_celdas, True):
        cerradas &= vecino
    return (cerradas & mascara) | (marcadas & mascara)


def unir_trabajos(geo, marcas):
    """Une las marcas de varias maquinas [(arreglo, espaciado)] y rellena
    las franjas angostas. Devuelve el arreglo de celdas trabajadas."""
    grilla = grilla_geocerca(geo)
    marcas = [m for m in marcas if m is not None]
    if not marcas:
        return np.zeros(grilla["mascara"].shape, dtype=bool)
    union = np.zeros(grilla["mascara"].shape, dtype=bool)
    for arreglo, _ in marcas:
        union |= arreglo
    radio = int(round(max(e for _, e in marcas) / 2 / grilla["lado"]))
    cerradas = rellenar_franjas_angostas(union, grilla["mascara"], radio)
    # La franja junto al limite cuenta donde el trabajo cubierto llega hasta ella.
    alcance = np.zeros_like(cerradas)
    for vecino in desplazados(cerradas, int(round(FRANJA_BORDE_M / grilla["lado"])), False):
        alcance |= vecino
    return cerradas | (alcance & grilla["franja_borde"])


def relleno_recibidor(geo, trabajos):
    """Huecos de una sola entrehilera entre pasadas de shaker (todos los
    shakers de la labor juntos, porque se reparten las hileras). La
    separacion entre entrehileras se mide con las pasadas largas; se rellena
    un hueco de ~2 entrehileras (+-TOLERANCIA_RECIBIDOR_M)."""
    grilla = grilla_geocerca(geo)
    relleno = np.zeros(grilla["mascara"].shape, dtype=bool)
    alineadas_por_maquina = []
    for t in trabajos:
        referencia, hileras = t[0], t[1]
        if referencia is None or not hileras:
            continue
        contorno_m = [punto_a_metros(p, referencia) for p in geo["contorno"]]
        alineadas, _ = filtrar_hileras_regulares([h for h in hileras if not es_pasada_de_contorno(h, contorno_m)])
        if alineadas and not solo_paso_por_el_borde(geo, referencia, alineadas):
            alineadas_por_maquina.append((referencia, alineadas))
    todas = [h for _, al in alineadas_por_maquina for h in al]
    if len(todas) < 3:
        return relleno
    direccion = hilera_referencia(todas).direccion
    ux, uy = direccion
    lineas = []
    for referencia, alineadas in alineadas_por_maquina:
        lineas += lineas_de_pasadas(geo, referencia, alineadas, direccion)
    lineas.sort()
    agrupadas = []
    for lat, desde, hasta in lineas:
        if agrupadas and lat - agrupadas[-1][0] < TOLERANCIA_MISMA_HILERA_M:
            agrupadas[-1][1], agrupadas[-1][2] = min(agrupadas[-1][1], desde), max(agrupadas[-1][2], hasta)
        else:
            agrupadas.append([lat, desde, hasta])
    # Ancho de una entrehilera: mediana de las separaciones entre pasadas
    # largas vecinas que caen en un rango razonable de huerto
    # (ENTREHILERA_MINIMA_M a ENTREHILERA_MAXIMA_M). Las pasadas cortadas o
    # repetidas dan distancias menores, y los saltos por el recibidor, el doble.
    largo_tipico = statistics.median(h - d for _, d, h in agrupadas)
    largas = [l for l in agrupadas if l[2] - l[1] >= 0.5 * largo_tipico]
    separaciones = [b[0] - a[0] for a, b in zip(largas, largas[1:])
                    if ENTREHILERA_MINIMA_M <= b[0] - a[0] <= ENTREHILERA_MAXIMA_M]
    if len(separaciones) < 3:
        return relleno
    separacion = statistics.median(separaciones)
    punto = lambda largo, lat: (largo * ux - lat * uy, largo * uy + lat * ux)
    # El hueco se mide entre pasadas largas vecinas (los tramos cortos que se
    # cruzan en medio no lo parten).
    for (lat1, d1, h1), (lat2, d2, h2) in zip(largas, largas[1:]):
        hueco = lat2 - lat1
        # Hasta una entrehilera saltada (~2 entrehileras entre pasadas): toda la
        # banda entre ambas pasadas cuenta como cosechada.
        if hueco <= 2 * separacion + TOLERANCIA_RECIBIDOR_M and min(h1, h2) > max(d1, d2):
            marcar_cuadrilatero(geo, punto(d1, lat1), punto(h1, lat1), punto(d2, lat2), punto(h2, lat2), relleno)
    # Por tramos a lo largo, con todas las pasadas (tambien las cortadas por
    # el GPS) en su posicion real: el mismo hueco maximo.
    tramos = [tramo for referencia, alineadas in alineadas_por_maquina
              for tramo in tramos_a_lo_largo(geo, referencia, alineadas, direccion)]
    rellenar_por_tramos(geo, tramos, 2 * separacion + TOLERANCIA_RECIBIDOR_M, direccion, relleno)
    return relleno & grilla["mascara"]


def celdas_trabajadas(geo, trabajos, labor=None):
    """Celdas trabajadas de una geocerca, uniendo todas las maquinas de una
    labor. trabajos: lista de (referencia, hileras) o (referencia, hileras,
    nombre_maquina) de cada maquina."""
    celdas = unir_trabajos(geo, [
        marcar_trabajo_maquina(geo, t[0], t[1], labor, separacion_vecinas_de(t[2], t[1]) if len(t) > 2 else None,
                               t[2] if len(t) > 2 else None)
        for t in trabajos])
    if labor in LABORES_HUECO_ENTREHILERA:
        celdas |= relleno_recibidor(geo, trabajos)
    return celdas


def fraccion_trabajada(geo, celdas_cubiertas):
    n_celdas = grilla_geocerca(geo)["n_celdas"]
    return int(celdas_cubiertas.sum()) / n_celdas if n_celdas else 0.0


def slug(texto):
    """Convierte un nombre en un identificador simple para nombres de archivo."""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = texto.lower()
    texto = re.sub(r"[^a-z0-9]+", "_", texto).strip("_")
    return texto or "cuartel"


def escapar_xml(texto):
    """Escapa caracteres especiales para que el texto sea valido dentro de un KML."""
    texto = str(texto)
    return (
        texto.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


# ---------------------------------------------------------------------------
# Exportacion a KML para revisar visualmente contra la foto satelital
# ---------------------------------------------------------------------------

# Colores KML (formato aabbggrr)
VERDE_CUARTEL_COMPLETO = "ff00ff00"
AZUL_HILERA_COMPLETA = "ffff8000"
ROJO_HILERA_PARCIAL = "ff0000ff"
GRIS_NO_CUENTA = "ff888888"
AMARILLO_DESCARTADO = "ff00ffff"
NEGRO_GEOCERCA = "ff000000"


def avance_total_por_geocerca(unidades_procesadas, geocercas, estado_avance):
    """
    Avance de cada geocerca POR LABOR y TEMPORADA (clave "labor|temporada").
    Dentro de una clave se unen las maquinas (lo repetido cuenta una vez). Se
    publica la temporada mas reciente de cada labor, con su repaso en curso si
    lo hay. El avance nunca baja. En barrido: pasadas completas y % en curso.
    "Revisar labor" no se publica como avance (va en las alarmas).
    Devuelve {nombre_geocerca: {"area_total_ha", "labores": {labor: {...}}}}.
    """
    trabajos = {}
    for nombre_maquina, hileras_por_geocerca, _ in unidades_procesadas:
        for (nombre_geo, clave), (referencia, hileras, _) in hileras_por_geocerca.items():
            if referencia is not None and hileras and labor_visible(clave) != LABOR_REVISAR:
                trabajos.setdefault((nombre_geo, clave), []).append((nombre_maquina, referencia, hileras))

    geos = {g["nombre"]: g for g in geocercas}
    calculado = {}
    for (nombre_geo, clave), lista in sorted(trabajos.items()):
        geo = geos.get(nombre_geo)
        if geo is None:
            continue
        estado = estado_avance_de(estado_avance, nombre_geo, clave)
        info = {"maquinas": sorted({m for m, _, _ in lista})}
        if clave == LABOR_CON_PASADAS:
            completas = len(estado["pasadas"])
            en_curso = estado["fraccion_en_curso"]
            # Con la primera pasada cerrada, la linea de barrido queda en 100 %
            # y lo que sigue (pasada nueva segun la regla de pasadas) es el
            # repaso: "Cuartel – Barrido – repaso".
            fraccion = 1.0 if completas else en_curso
            info.update({
                "pasadas_completas": completas,
                "porcentaje_en_curso": round(en_curso * 100, 1),
                "trabajado_ha": round(fraccion * geo["area_ha"], 4),
                "porcentaje": round(fraccion * 100, 1),
                "completo": completas > 0,
                # Dia en que se cerro cada pasada completa (para el informe del cliente).
                "cierres": [dia_local(p[1]).isoformat() for p in estado["pasadas"]],
            })
            if completas and (en_curso > 0 or completas > 1):
                info["repaso"] = {
                    "repasos_completos": completas - 1,
                    "trabajado_ha": round(en_curso * geo["area_ha"], 4),
                    "porcentaje": round(en_curso * 100, 1),
                }
        else:
            fraccion = max(estado["max_fraccion"], fraccion_trabajada(
                geo, celdas_trabajadas(geo, [(ref, hs, m) for m, ref, hs in lista], regla_de(clave))))
            if fraccion >= UMBRAL_CIERRE_PORCENTAJE:
                fraccion = 1.0  # cuartel completo: area total
            estado["max_fraccion"] = fraccion
            info.update({
                "trabajado_ha": round(fraccion * geo["area_ha"], 4),
                "porcentaje": round(fraccion * 100, 1),
                "completo": bool(fraccion >= UMBRAL_CIERRE_PORCENTAJE),
                "temporada": temporada_de_clave(clave),
            })
            if estado.get("fecha_completo"):
                info["fecha_completo"] = estado["fecha_completo"]
        calculado[(nombre_geo, clave)] = info

    avance = {}
    for (nombre_geo, clave), info in calculado.items():
        labor, repaso = labor_visible(clave), repaso_de_clave(clave)
        if repaso:
            continue
        entrada = avance.setdefault(nombre_geo, {"area_total_ha": round(geos[nombre_geo]["area_ha"], 4), "labores": {}})
        previa = entrada["labores"].get(labor)
        if previa and (previa.get("temporada") or "") > (info.get("temporada") or ""):
            continue  # se publica la temporada mas reciente
        info = dict(info)
        # Repaso en curso de esa temporada (labor repetida en el mismo cuartel).
        repasos = sorted((repaso_de_clave(c), i) for (g, c), i in calculado.items()
                         if g == nombre_geo and repaso_de_clave(c) and c.rsplit("|", 1)[0] == clave)
        if repasos:
            n, ri = repasos[-1]
            info["repaso"] = {"repasos_completos": sum(1 for _, i in repasos if i["completo"]),
                              "numero": n, "trabajado_ha": ri["trabajado_ha"], "porcentaje": ri["porcentaje"]}
        entrada["labores"][labor] = info
    return avance


def labor_completa(avance_total, nombre_geo, labor):
    return avance_total.get(nombre_geo, {}).get("labores", {}).get(labor, {}).get("completo", False)


def exportar_kml(ruta_salida, unidades_procesadas, geocercas, avance_total):
    """
    unidades_procesadas: lista de (nombre_unidad, hileras_por_geocerca, descartados)
        hileras_por_geocerca: dict {nombre_geocerca: (referencia, hileras)}
    avance_total: resultado de avance_total_por_geocerca (suma de TODAS las
        maquinas, aunque este KML muestre solo algunas).
    Genera un archivo KML: contorno de cada geocerca (marcada COMPLETA si
    entre todas las maquinas se llego al umbral de cierre). Hileras: verde
    si el cuartel esta terminado, azul si la hilera llego de borde a borde,
    rojo si es parcial, gris si es un tramo cruzado que no cuenta. Tramos
    descartados en amarillo.
    """
    partes = ['<?xml version="1.0" encoding="UTF-8"?>',
              '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>']

    partes.append('<Folder><name>Cuarteles (geocercas)</name>')
    for geo in geocercas:
        labores = avance_total.get(geo["nombre"], {}).get("labores", {})
        completas = sorted(l for l, info in labores.items() if info.get("completo"))

        color_borde = NEGRO_GEOCERCA
        etiqueta = (f"COMPLETA: {', '.join(completas)}" if completas else f"{geo['area_ha']:.2f} ha")
        coords = " ".join(f"{lon},{lat},0" for lon, lat in geo["contorno"] + [geo["contorno"][0]])
        nombre_geo_seguro = escapar_xml(geo["nombre"])
        partes.append(
            f'<Placemark><name>{nombre_geo_seguro} ({etiqueta})</name>'
            f'<Style><LineStyle><color>{color_borde}</color><width>6</width></LineStyle>'
            f'<PolyStyle><fill>0</fill></PolyStyle></Style>'
            f'<Polygon><outerBoundaryIs><LinearRing><coordinates>{coords}'
            f'</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>'
        )
    partes.append('</Folder>')

    for nombre_unidad, hileras_por_geocerca, descartados in unidades_procesadas:
        nombre_unidad_seguro = escapar_xml(nombre_unidad)
        partes.append(f'<Folder><name>{nombre_unidad_seguro}</name>')

        for (nombre_geo, clave), (referencia, hileras, area_acumulada_ha) in hileras_por_geocerca.items():
            if referencia is None:
                continue
            geo = next((g for g in geocercas if g["nombre"] == nombre_geo), None)
            geocerca_completa = labor_completa(avance_total, nombre_geo, labor_visible(clave))
            _, cruzadas = filtrar_hileras_regulares(hileras)
            ids_cruzadas = {h.id for h in cruzadas}
            contorno_m = [punto_a_metros(p, referencia) for p in geo["contorno"]] if geo else []

            nombre_geo_seguro = escapar_xml(nombre_geo)
            for h in hileras:
                p1_m = (h.origen[0] + h.direccion[0] * h.min_proy, h.origen[1] + h.direccion[1] * h.min_proy)
                p2_m = (h.origen[0] + h.direccion[0] * h.max_proy, h.origen[1] + h.direccion[1] * h.max_proy)
                if math.hypot(p2_m[0] - p1_m[0], p2_m[1] - p1_m[1]) < 1.0:
                    continue
                lon1, lat1 = metros_a_punto(p1_m, referencia)
                lon2, lat2 = metros_a_punto(p2_m, referencia)
                if not all(math.isfinite(v) for v in (lon1, lat1, lon2, lat2)):
                    continue
                if geocerca_completa:
                    color_hilera, etiqueta = VERDE_CUARTEL_COMPLETO, " (cuartel completo)"
                elif h.id in ids_cruzadas:
                    color_hilera, etiqueta = GRIS_NO_CUENTA, " (no cuenta)"
                elif contorno_m and hilera_llega_a_los_bordes(h, contorno_m):
                    color_hilera, etiqueta = AZUL_HILERA_COMPLETA, " (hilera completa)"
                else:
                    color_hilera, etiqueta = ROJO_HILERA_PARCIAL, " (hilera parcial)"
                partes.append(
                    f'<Placemark><name>{nombre_geo_seguro} - Hilera {h.id}{etiqueta}</name>'
                    f'<Style><LineStyle><color>{color_hilera}</color><width>3</width>'
                    f'</LineStyle></Style>'
                    f'<LineString><coordinates>{lon1},{lat1},0 {lon2},{lat2},0'
                    f'</coordinates></LineString></Placemark>'
                )

        for (lon1, lat1), (lon2, lat2) in descartados:
            if not all(math.isfinite(v) for v in (lon1, lat1, lon2, lat2)):
                continue
            if lon1 == lon2 and lat1 == lat2:
                continue
            partes.append(
                '<Placemark><name>Descartado (fuera de geocerca o traslado)</name>'
                f'<Style><LineStyle><color>{AMARILLO_DESCARTADO}</color><width>3</width>'
                '</LineStyle></Style>'
                f'<LineString><coordinates>{lon1},{lat1},0 {lon2},{lat2},0'
                '</coordinates></LineString></Placemark>'
            )

        partes.append('</Folder>')

    partes.append('</Document></kml>')

    with open(ruta_salida, "w", encoding="utf-8") as f:
        f.write("".join(partes))


# ---------------------------------------------------------------------------
# Persistencia: memoria por unidad + geocerca
# ---------------------------------------------------------------------------

def ruta_memoria(unit_id, nombre_geocerca, labor):
    # La labor va en el nombre: si una maquina cambia de labor, lo ya hecho
    # queda en la labor anterior. El codigo corto evita que dos nombres
    # parecidos (ej. con y sin tilde) compartan el mismo archivo.
    codigo = hashlib.md5(nombre_geocerca.encode("utf-8")).hexdigest()[:6]
    return os.path.join(CARPETA_MEMORIA,
                        f"unidad_{unit_id}_{slug(labor)}_cuartel_{slug(nombre_geocerca)}_{codigo}.json")


def cargar_estado(unit_id, nombre_geocerca, labor):
    ruta = ruta_memoria(unit_id, nombre_geocerca, labor)
    if not os.path.exists(ruta):
        return None, [], 0.0
    with open(ruta, "r", encoding="utf-8") as f:
        data = json.load(f)
    referencia = tuple(data["referencia"]) if data.get("referencia") else None
    hileras = [Hilera.from_dict(d) for d in data.get("hileras", [])]
    area_acumulada_ha = data.get("area_acumulada_ha", 0.0)
    return referencia, hileras, area_acumulada_ha


# Indice de claves (labor|temporada) que tiene en memoria cada maquina y
# geocerca: {"unit_id": {geocerca: [claves]}} (memoria_hileras/_claves.json).
RUTA_CLAVES = os.path.join(CARPETA_MEMORIA, "_claves.json")
CLAVES = {}
RUTA_TEMPORADAS = os.path.join(CARPETA_MEMORIA, "_temporadas.json")
RUTA_ALARMAS = os.path.join(CARPETA_DATOS, "alarmas.json")


def cargar_claves():
    CLAVES.clear()
    if os.path.exists(RUTA_CLAVES):
        with open(RUTA_CLAVES, "r", encoding="utf-8") as f:
            CLAVES.update(json.load(f))
    if os.path.exists(RUTA_TEMPORADAS):
        with open(RUTA_TEMPORADAS, "r", encoding="utf-8") as f:
            SHAKERS_POR_CAMPO.update(json.load(f).get("shakers_por_campo", {}))


_TEMPORADAS_LEIDAS = []


def labor_efectiva(unidad, fecha, lugar=None):
    """Labor del dia (pedido del usuario 27-oct-2026: en todas partes): la del
    calendario de temporadas (config.json -> calendario_labores) y lo que paso
    en el campo (Raleo, "Revisar labor", Recoleccion con tractor...). lugar =
    geocerca o campo (para la recoleccion con tractor); fecha = date o texto."""
    if not _TEMPORADAS_LEIDAS:
        _TEMPORADAS_LEIDAS.append(True)
        if os.path.exists(RUTA_TEMPORADAS) and not SHAKERS_POR_CAMPO:
            with open(RUTA_TEMPORADAS, "r", encoding="utf-8") as f:
                SHAKERS_POR_CAMPO.update(json.load(f).get("shakers_por_campo", {}))
    if isinstance(fecha, str):
        fecha = date.fromisoformat(fecha[:10])
    try:
        return labor_del_dia(unidad, fecha, raiz_campo(lugar) if lugar else "")
    except Exception:
        return labor_de(unidad)


def guardar_claves():
    with open(RUTA_CLAVES, "w", encoding="utf-8") as f:
        json.dump(CLAVES, f, ensure_ascii=False)
    with open(RUTA_TEMPORADAS, "w", encoding="utf-8") as f:
        json.dump({"shakers_por_campo": SHAKERS_POR_CAMPO}, f, ensure_ascii=False, indent=1)


def claves_de(unit_id, nombre_geocerca):
    return CLAVES.get(str(unit_id), {}).get(nombre_geocerca, [])


def alarmas_trabajo_sin_ha():
    """Alarma "Trabajo sin hectareas" (pedido del usuario 26-oct-2026): una
    maquina trabajo 1 h o mas en un dia dentro de una geocerca en uso (no el
    patio CYH) y le da 0 ha. Con el motivo: cuartel ya completo en la
    temporada, Revisar labor (SBS fuera de cosecha y raleo), fuera de
    temporada, o pasadas que no cuentan. Usa las horas del tablero de la flota
    (sus 30 dias) y reemplaza las de esos dias en alarmas.json."""
    if not os.path.exists(RUTA_FLOTA):
        return
    with open(RUTA_FLOTA, "r", encoding="utf-8") as f:
        flota = json.load(f)
    en_uso = set()
    if os.path.exists(RUTA_GEOCERCAS_WEB):
        with open(RUTA_GEOCERCAS_WEB, "r", encoding="utf-8") as f:
            en_uso = set(json.load(f))
    ha = {}
    historico = cargar_historico()
    for r in historico:
        k = (r["maquina"], r["fecha"], r["cuartel"])
        ha[k] = ha.get(k, 0.0) + r["area_trabajada_ha"]
    # Solo dias ya calculados (hoy todavia no tiene hectareas).
    ultimo = max((r["fecha"] for r in historico), default="")
    avance = cargar_estado_avance()
    unidades = {u["nombre"]: u for u in UNIDADES}
    nuevas, fechas = [], set()
    for m in flota.get("maquinas", []):
        u = unidades.get(m["nombre"])
        if not u:
            continue
        for d in m.get("dias", []):
            if d["fecha"] > ultimo:
                continue
            fechas.add(d["fecha"])
            for g, h in (d.get("horas_geocercas") or {}).items():
                if h < 1 or g == GEOCERCA_PATIO or (en_uso and g not in en_uso) or ha.get((m["nombre"], d["fecha"], g), 0) > 0:
                    continue
                dia = date.fromisoformat(d["fecha"])
                labor = labor_del_dia(u, dia, raiz_campo(g))
                if labor == LABOR_REVISAR:
                    motivo = "Revisar labor: Shacker SBS fuera de cosecha y raleo (no suma hasta definir la labor)"
                elif labor == LABOR_CON_PASADAS:
                    motivo = "barrido sin pasada nueva (pasadas sueltas, giros o día sin trabajo)"
                else:
                    est = avance.get(clave_avance(g, clave_labor(labor, dia, u))) or {}
                    if est.get("max_fraccion", 0) >= 1.0 and est.get("fecha_completo", d["fecha"]) < d["fecha"]:
                        motivo = (f"cuartel ya completo en la temporada {temporada_de(labor, dia)}"
                                  + (f" (completo el {est['fecha_completo']})" if est.get("fecha_completo") else ""))
                    elif not en_temporada(labor, dia):
                        motivo = "fuera de temporada"
                    else:
                        motivo = "pasadas que no cuentan (traslado, giros, pasadas sueltas o solo por el borde)"
                nuevas.append({"fecha": d["fecha"], "maquina": m["nombre"], "cuartel": g, "labor": labor,
                               "tipo": "Trabajo sin hectáreas", "ha": 0.0, "horas": round(h, 1), "motivo": motivo,
                               "temporada": temporada_de(labor, dia) if labor not in (LABOR_CON_PASADAS,) else None})
    previas = []
    if os.path.exists(RUTA_ALARMAS):
        with open(RUTA_ALARMAS, "r", encoding="utf-8") as f:
            previas = json.load(f)
    previas = [a for a in previas if not (a["tipo"] == "Trabajo sin hectáreas" and a["fecha"] in fechas)]
    with open(RUTA_ALARMAS, "w", encoding="utf-8") as f:
        json.dump(sorted(previas + nuevas, key=lambda a: (a["fecha"], a["maquina"])), f, ensure_ascii=False, indent=1)
    print(f"Alarmas 'Trabajo sin hectareas': {len(nuevas)} en los {len(fechas)} dias del tablero.")


def guardar_alarmas(nuevas, desde_fecha=None):
    """docs/datos/alarmas.json: fuera de temporada, revisar labor y repasos.
    Las del periodo recalculado se reemplazan; las anteriores se mantienen."""
    previas = []
    if os.path.exists(RUTA_ALARMAS):
        with open(RUTA_ALARMAS, "r", encoding="utf-8") as f:
            previas = json.load(f)
    if desde_fecha:
        previas = [a for a in previas if a["fecha"] < desde_fecha]
    vistas = {(a["fecha"], a["maquina"], a["cuartel"], a["tipo"]) for a in previas}
    for a in nuevas:
        if (a["fecha"], a["maquina"], a["cuartel"], a["tipo"]) not in vistas:
            previas.append(a)
            vistas.add((a["fecha"], a["maquina"], a["cuartel"], a["tipo"]))
    with open(RUTA_ALARMAS, "w", encoding="utf-8") as f:
        json.dump(sorted(previas, key=lambda a: (a["fecha"], a["maquina"])), f, ensure_ascii=False, indent=1)


def guardar_estado(unit_id, nombre_geocerca, labor, referencia, hileras, area_acumulada_ha):
    lista = CLAVES.setdefault(str(unit_id), {}).setdefault(nombre_geocerca, [])
    if labor not in lista:
        lista.append(labor)
    ruta = ruta_memoria(unit_id, nombre_geocerca, labor)
    data = {
        "referencia": list(referencia) if referencia else None,
        "labor": labor,
        "hileras": [h.to_dict() for h in hileras],
        "area_acumulada_ha": area_acumulada_ha,
    }
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def cargar_estado_avance():
    if not os.path.exists(RUTA_ESTADO_AVANCE):
        return {}
    with open(RUTA_ESTADO_AVANCE, "r", encoding="utf-8") as f:
        return json.load(f)


def guardar_estado_avance(estado):
    with open(RUTA_ESTADO_AVANCE, "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False)


def cargar_estilos():
    cargar_claves()
    ESTILOS.clear()
    ESTILOS_CAMPO.clear()
    INTERVALOS_GPS.clear()
    if os.path.exists(RUTA_ESTILOS):
        with open(RUTA_ESTILOS, "r", encoding="utf-8") as f:
            data = json.load(f)
        ESTILOS.update(data.get("por_dia", {}))
        ESTILOS_CAMPO.update(data.get("por_campo", {}))
        INTERVALOS_GPS.update(data.get("intervalo_gps", {}))
    ESTILOS_CAMPO_REFERENCIA.clear()
    ESTILOS_CAMPO_REFERENCIA.update(ESTILOS_CAMPO)


def guardar_estilos():
    guardar_claves()
    with open(RUTA_ESTILOS, "w", encoding="utf-8") as f:
        json.dump({"por_dia": ESTILOS, "por_campo": ESTILOS_CAMPO, "intervalo_gps": INTERVALOS_GPS},
                  f, ensure_ascii=False, indent=0, sort_keys=True)


def cargar_geocercas_conocidas():
    """{id_wialon: nombre} de las geocercas ya procesadas, o None la primera vez."""
    if not os.path.exists(RUTA_GEOCERCAS_CONOCIDAS):
        return None
    with open(RUTA_GEOCERCAS_CONOCIDAS, "r", encoding="utf-8") as f:
        return json.load(f)


def guardar_geocercas_web(geocercas):
    """Contorno y area de las geocercas en uso, para los mapas del informe."""
    with open(RUTA_GEOCERCAS_WEB, "w", encoding="utf-8") as f:
        json.dump({g["nombre"]: {"area_ha": round(g["area_ha"], 4),
                                 "contorno": [[round(p[0], 6), round(p[1], 6)] for p in g["contorno"]]}
                   for g in geocercas}, f, ensure_ascii=False, separators=(",", ":"))
    # Campos unidos (nombres distintos del mismo campo) para el filtro de campo
    # de la pagina y el informe: se publican desde config.json.
    escribir_campos_web(sorted(g["nombre"] for g in geocercas))


def campo_de_cuartel(nombre_cuartel):
    """Campo de un cuartel con los nombres unidos (mismo criterio que campoDe()
    de la pagina): "El Volcan Nueces 3" -> "El Volcan"; las "Nueva geocerca"
    son cada una su campo."""
    raiz = raiz_campo(nombre_cuartel)
    if raiz.startswith("nueva geocerca"):
        return nombre_cuartel
    unidos = {r: k for k, v in CONFIG.get("campos_unidos", {}).items() for r in v}
    if raiz in unidos:
        return unidos[raiz]
    palabras = []
    for p in re.split(r"[\s_]+", nombre_cuartel):
        if re.search(r"\d", p):
            break
        if p:
            palabras.append(p)
    return " ".join(palabras) or nombre_cuartel


CAMPOS_FUERA_DE_LISTA = {"maquina", "cliente"}  # geocercas de prueba de Wialon ("Maquina 4 Cliente 1")


def nombre_lista_campo(campo):
    """Nombre limpio para la lista "Buscar campo" de la pagina (pedido del
    usuario 22-oct-2026); el nombre interno del campo no cambia. None = no va
    en la lista (nombres basura como "Ag. nnnn")."""
    nueva = re.match(r"nueva geocerca \(id [\d]+-(\d+)\)", campo, re.I)
    if nueva:
        return f"Nueva geocerca …{nueva.group(1)}"
    n = re.sub(r"\s*\(id\b.*$", "", campo).replace("_", " ")
    palabras = [w for w in n.split() if not re.search(r"(.)\1{3,}", w, re.I)]
    while palabras and re.sub(r"[^\w]", "", palabras[-1]).lower() in ("cuartel", "c", "campo", "") or palabras[-1].isdigit():
        palabras.pop()
    n = " ".join(palabras).strip(" ,.-")
    if not n or len(re.sub(r"[^\w]", "", n)) < 3 or n.lower() in CAMPOS_FUERA_DE_LISTA:
        return None
    if n == n.lower():
        n = " ".join(w[:1].upper() + w[1:] for w in n.split())
    return n


def escribir_campos_web(cuarteles):
    """docs/datos/campos.json: campos unidos, cuarteles en uso, lista de campos
    de Wialon y equivalencias planilla -> Wialon (config.json ->
    equivalencias_campos, las edita el usuario desde la pagina)."""
    campos = {}
    for c in cuarteles:
        nombre = campo_de_cuartel(c)
        campos.setdefault(unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode().lower(), nombre)
    with open(os.path.join(CARPETA_DATOS, "campos.json"), "w", encoding="utf-8") as f:
        json.dump({"campos_unidos": CONFIG.get("campos_unidos", {}), "cuarteles": cuarteles,
                   "campos": sorted(campos.values(), key=lambda x: x.lower()),
                   "nombres_lista": {c: nombre_lista_campo(c) for c in campos.values() if nombre_lista_campo(c)},
                   "equivalencias": CONFIG.get("equivalencias_campos", {})}, f, ensure_ascii=False, indent=1)


def guardar_geocercas_conocidas(geocercas):
    with open(RUTA_GEOCERCAS_CONOCIDAS, "w", encoding="utf-8") as f:
        json.dump({g["id_wialon"]: g["nombre"] for g in geocercas}, f, ensure_ascii=False, indent=1)


def alerta_visible(alerta):
    """Filtros del panel: horas minimas y forma de campo (no camino)."""
    return (alerta["horas"] >= HORAS_MINIMAS_ALERTA
            and alerta.get("lineas", 99) >= MINIMO_LINEAS_TRABAJO
            and alerta.get("ancho_m", 999) >= ANCHO_MINIMO_TRABAJO_M)


def agrupar_alertas(alertas, fecha_panel):
    """Una linea por maquina y lugar: 'trabajando hace N dias sin geocerca',
    con N = dias desde la primera vez (dentro del plazo) que trabajo ahi."""
    grupos = []
    for a in sorted(alertas, key=lambda a: a["fecha"]):
        for g in grupos:
            if g["maquina"] == a["maquina"] and math.hypot(
                    (a["lat"] - g["lat"]) * METROS_POR_GRADO_LAT,
                    (a["lon"] - g["lon"]) * 111320.0 * math.cos(math.radians(a["lat"]))) <= DISTANCIA_MISMO_LUGAR_M:
                g["dias_trabajados"].add(a["fecha"])
                g["horas"] += a["horas"]
                g["ha_aprox"] += a["ha_aprox"]
                g["ultima_fecha"] = a["fecha"]
                break
        else:
            grupos.append({"maquina": a["maquina"], "labor": a["labor"], "lat": a["lat"], "lon": a["lon"],
                           "mapa": a["mapa"], "primera_fecha": a["fecha"], "ultima_fecha": a["fecha"],
                           "dias_trabajados": {a["fecha"]}, "horas": a["horas"], "ha_aprox": a["ha_aprox"]})
    panel = datetime.strptime(fecha_panel, "%Y-%m-%d").date()
    for g in grupos:
        g["hace_dias"] = (panel - datetime.strptime(g["primera_fecha"], "%Y-%m-%d").date()).days
        g["dias_trabajados"] = len(g["dias_trabajados"])
        g["horas"] = round(g["horas"], 1)
        g["ha_aprox"] = round(g["ha_aprox"], 1)
    return sorted(grupos, key=lambda g: (-g["hace_dias"], g["maquina"]))


def actualizar_estado_maquinas(extra, fecha_inicio, fecha_fin, geocercas, patio):
    """Panel de la web: maquinas en el patio el ultimo dia y trabajo fuera de
    geocercas de los ultimos DIAS_ALERTAS dias, una linea por maquina y
    lugar. Las alertas de los dias recien procesados se reemplazan; las que
    ya caen dentro de alguna geocerca (creada despues) se eliminan."""
    anteriores = []
    if os.path.exists(RUTA_ESTADO_MAQUINAS):
        with open(RUTA_ESTADO_MAQUINAS, "r", encoding="utf-8") as f:
            anteriores = json.load(f).get("alertas", [])
    desde, hasta = fecha_inicio.strftime("%Y-%m-%d"), fecha_fin.strftime("%Y-%m-%d")
    limite = (fecha_fin - timedelta(days=DIAS_ALERTAS - 1)).strftime("%Y-%m-%d")
    alertas = [a for a in anteriores if not (desde <= a["fecha"] <= hasta)] + extra["alertas"]
    referencia = geocercas + ([patio] if patio else [])
    alertas = [a for a in alertas if a["fecha"] >= limite and not alerta_resuelta(a, referencia)]
    alertas.sort(key=lambda a: (a["fecha"], a["maquina"]), reverse=True)
    estado = {
        "fecha": hasta,
        "patio": GEOCERCA_PATIO,
        "en_patio": sorted(extra["en_patio"]),
        "maquinas_con_datos": len(extra["con_datos"]),
        "sin_geocerca": agrupar_alertas([a for a in alertas if alerta_visible(a)], hasta),
        "alertas": alertas,
    }
    with open(RUTA_ESTADO_MAQUINAS, "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False, indent=1)
    return estado


def clave_avance(nombre_geo, labor):
    return f"{nombre_geo}||{labor}"


def estado_avance_de(estado, nombre_geo, labor):
    return estado.setdefault(clave_avance(nombre_geo, labor), {
        "max_fraccion": 0.0, "pasadas": [], "tramos_ultima": [], "en_curso": [], "fraccion_en_curso": 0.0,
    })


# ---------------------------------------------------------------------------
# Historico acumulado (para la pagina web)
# ---------------------------------------------------------------------------

def cargar_historico():
    if not os.path.exists(RUTA_HISTORICO):
        return []
    with open(RUTA_HISTORICO, "r", encoding="utf-8") as f:
        return json.load(f)


def guardar_historico(registros):
    with open(RUTA_HISTORICO, "w", encoding="utf-8") as f:
        json.dump(registros, f, ensure_ascii=False, indent=2)


def actualizar_historico(df_resumen):
    historico = cargar_historico()
    indice = {(r["fecha"], r["maquina"], r["cuartel"], r.get("labor") + (f"|repaso{r['repaso']}" if r.get("repaso") else "")): i
              for i, r in enumerate(historico)}

    for _, fila in df_resumen.iterrows():
        registro = {
            "fecha": fila["Fecha"],
            "maquina": fila["Máquina"],
            "cuartel": str(fila["Cuartel"]),
            "labor": str(fila["Labor"]),
            "n_hileras": int(fila["N° hileras conocidas"]),
            "area_total_ha": float(fila["Área real del cuartel (ha)"]),
            "area_trabajada_ha": float(fila["Hectáreas trabajadas del cuartel"]),
        }
        # Temporada de la labor; repaso y alarma solo cuando corresponden.
        if fila.get("Temporada") is not None and str(fila.get("Temporada")) != "nan":
            registro["temporada"] = str(fila["Temporada"])
        if fila.get("Repaso") and str(fila.get("Repaso")) != "nan" and int(fila["Repaso"]):
            registro["repaso"] = int(fila["Repaso"])
        if fila.get("Alarma") and str(fila.get("Alarma")) != "nan":
            registro["alarma"] = str(fila["Alarma"])
        clave = (registro["fecha"], registro["maquina"], registro["cuartel"], registro["labor"])
        if registro.get("repaso"):
            clave = clave[:3] + (f"{registro['labor']}|repaso{registro['repaso']}",)
        if clave in indice:
            historico[indice[clave]] = registro
        else:
            historico.append(registro)
            indice[clave] = len(historico) - 1

    guardar_historico(historico)


# ---------------------------------------------------------------------------
# Orquestacion principal
# ---------------------------------------------------------------------------

def generar_reporte(sid, geocercas, estado_avance, fecha_inicio=None, fecha_fin=None,
                    geocercas_referencia=None, patio=None, detectar_fuera=True):
    """
    Procesa los dias en orden cronologico. El avance se calcula por geocerca
    y LABOR: dentro de una labor se unen las maquinas (lo repetido cuenta una
    vez) y las hectareas nuevas se acreditan a la maquina que las cubrio
    primero (cada dia, las maquinas se procesan en el orden en que entraron
    a la geocerca). El avance de cada geocerca + labor nunca baja. En la
    labor de barrido se cuentan pasadas completas (ver avanzar_pasadas).

    Ademas, si detectar_fuera: registra el trabajo fuera de toda geocerca de
    `geocercas_referencia` (y fuera del patio) de los ultimos DIAS_ALERTAS
    dias, y que maquinas terminan el ultimo dia en el patio.
    Devuelve (resumen, detalle, resultado_por_unidad, diagnostico, extra).
    """
    fecha_inicio = fecha_inicio or FECHA_INICIO
    fecha_fin = fecha_fin or FECHA_FIN
    if geocercas_referencia is None:
        geocercas_referencia = geocercas
    extra = {"alertas": [], "en_patio": [], "con_datos": []}
    filas_resumen = []
    filas_detalle = []
    diagnostico = {geo["nombre"]: 0 for geo in geocercas}  # puntos totales vistos por geocerca
    descartados = {u["id"]: [] for u in UNIDADES}
    estado = {}  # (unit_id, nombre_geo, clave) -> [referencia, hileras, area_acreditada_ha]

    def estado_de(unidad, geo, clave):
        k = (unidad["id"], geo["nombre"], clave)
        if k not in estado:
            estado[k] = list(cargar_estado(unidad["id"], geo["nombre"], clave))
        return estado[k]

    marcas = {}  # (unit_id, nombre_geo, clave) -> marcas de esa maquina (se recalculan si trabaja)
    cobertura = {}  # (nombre_geo, clave) -> celdas trabajadas actuales de esa labor y temporada

    def con_memoria(u, geo, clave):
        return (u["id"], geo["nombre"], clave) in estado or clave in claves_de(u["id"], geo["nombre"])

    def cobertura_actual(geo, clave):
        """Union de las celdas de todas las maquinas con esa clave (labor|temporada)."""
        clave_cobertura = (geo["nombre"], clave)
        regla = regla_de(clave)
        if clave_cobertura not in cobertura:
            lista, trabajos = [], []
            for u in UNIDADES:
                if not con_memoria(u, geo, clave):
                    continue
                k = (u["id"], geo["nombre"], clave)
                referencia, hileras, _ = estado_de(u, geo, clave)
                if k not in marcas:
                    marcas[k] = marcar_trabajo_maquina(geo, referencia, hileras, regla,
                                                       separacion_vecinas_de(u["nombre"], hileras), u["nombre"])
                lista.append(marcas[k])
                trabajos.append((referencia, hileras))
            cobertura[clave_cobertura] = unir_trabajos(geo, lista)
            if regla in LABORES_HUECO_ENTREHILERA:
                cobertura[clave_cobertura] |= relleno_recibidor(geo, trabajos)
        return cobertura[clave_cobertura]

    indice = indice_geocercas(geocercas)
    geocercas_por_nombre = {g["nombre"]: g for g in geocercas}
    indice_referencia = indice if geocercas_referencia is geocercas else indice_geocercas(geocercas_referencia)
    # Solo trabajo reciente: en un recalculo del año no se detecta en dias viejos.
    hoy_chile = datetime.now(ZONA_HORARIA).date()
    desde_alertas = datetime(hoy_chile.year, hoy_chile.month, hoy_chile.day) - timedelta(days=DIAS_ALERTAS)
    dia = fecha_inicio
    while dia <= fecha_fin:
        fecha_str = dia.strftime("%Y-%m-%d")
        ESTILOS_CAMPO_REFERENCIA.clear()
        ESTILOS_CAMPO_REFERENCIA.update(ESTILOS_CAMPO)
        entradas = {geo["nombre"]: [] for geo in geocercas}  # geo -> [(hora_entrada, unidad, puntos)]
        for unidad in UNIDADES_A_CALCULAR:
            mensajes = obtener_mensajes(sid, unidad["id"], dia)
            puntos = [
                {"punto": (m["pos"]["x"], m["pos"]["y"]), "t": m.get("t")}
                for m in mensajes if m.get("pos")
            ]
            if len(puntos) < 3:
                continue
            por_geocerca = resolver_conflictos_del_dia(repartir_puntos_por_geocerca(puntos, indice), geocercas_por_nombre)
            intervalos = [b["t"] - a["t"] for a, b in zip(puntos, puntos[1:]) if a["t"] and b["t"] and b["t"] > a["t"]]
            if intervalos:
                INTERVALOS_GPS[f"{unidad['nombre']}||{fecha_str}"] = round(statistics.median(intervalos), 1)
            if labor_de(unidad) in LABORES_CON_PATRON and por_geocerca:
                estilo = separacion_del_dia(list(por_geocerca.values()))
                if estilo is not None:
                    ESTILOS[f"{unidad['nombre']}||{fecha_str}"] = round(estilo, 1)
            if detectar_fuera:
                if dia == fecha_fin:
                    extra["con_datos"].append(unidad["nombre"])
                    if patio and punto_en_poligono(puntos[-1]["punto"], patio["contorno"]):
                        extra["en_patio"].append(unidad["nombre"])
                if dia >= desde_alertas:
                    por_referencia = (por_geocerca if indice_referencia is indice
                                      else repartir_puntos_por_geocerca(puntos, indice_referencia))
                    dentro = {p.get("origen", id(p)) for lista in por_referencia.values() for p in lista}
                    if patio:
                        x1, y1, x2, y2 = patio["bbox"]
                        dentro |= {id(p) for p in puntos
                                   if x1 <= p["punto"][0] <= x2 and y1 <= p["punto"][1] <= y2
                                   and punto_en_poligono(p["punto"], patio["contorno"])}
                    extra["alertas"] += detectar_trabajo_fuera(unidad, fecha_str, puntos, dentro)
            for nombre_geo, puntos_geo in por_geocerca.items():
                if trabajo_descartado(unidad["nombre"], fecha_str, nombre_geo):
                    print(f"  [descartado en config] {fecha_str} - {unidad['nombre']} - {nombre_geo}")
                    continue
                diagnostico[nombre_geo] += len(puntos_geo)
                if len(puntos_geo) >= MINIMO_PUNTOS_EN_GEOCERCA:
                    hora_entrada = min((p["t"] for p in puntos_geo if p["t"] is not None), default=0)
                    entradas[nombre_geo].append((hora_entrada, unidad, puntos_geo))

        # Campos donde un shaker de suelo (remecido) trabajo hoy (ene-may):
        # desde ese dia, un tractor de picado ahi es recoleccion.
        if 1 <= dia.month <= 5:
            for nombre_geo, lista in entradas.items():
                if any(labor_de(u) in LABORES_SHAKER for _, u, _ in lista):
                    clave_campo = f"{raiz_campo(nombre_geo)}||{dia.year}"
                    if clave_campo not in SHAKERS_POR_CAMPO or SHAKERS_POR_CAMPO[clave_campo] > fecha_str:
                        SHAKERS_POR_CAMPO[clave_campo] = fecha_str

        for geo in geocercas:
            barrido_hoy = []  # [(unidad, tramos, hileras, ids_antes, n_puntos)] de las barredoras

            def registrar(unidad, clave, hileras, ids_antes, n_puntos, area_trabajada_ha, resumen_avance, alarma=None):
                k = (unidad["id"], geo["nombre"], clave)
                labor = labor_visible(clave)
                estado[k][2] += area_trabajada_ha
                alineadas, _ = filtrar_hileras_regulares(hileras)
                if round(area_trabajada_ha, 2) > 0:
                    for h in alineadas:
                        if h.id not in ids_antes:
                            filas_detalle.append({
                                "Fecha": fecha_str,
                                "Máquina": unidad["nombre"],
                                "Labor": labor,
                                "Cuartel": geo["nombre"],
                                "Hilera": h.id,
                                "Máx. pasadas (acumulado)": contar_pasadas_max(h.intervalos),
                            })
                    filas_resumen.append({
                        "Fecha": fecha_str,
                        "Máquina": unidad["nombre"],
                        "Labor": labor,
                        "Cuartel": geo["nombre"],
                        "N° hileras conocidas": len(alineadas),
                        "Área acumulada trabajada (ha)": round(estado[k][2], 2),
                        "Área real del cuartel (ha)": round(geo["area_ha"], 2),
                        "Hectáreas trabajadas del cuartel": round(area_trabajada_ha, 2),
                        "Temporada": temporada_de_clave(clave),
                        "Repaso": repaso_de_clave(clave),
                        "Alarma": alarma,
                    })
                    if alarma:
                        ALARMAS.append({"fecha": fecha_str, "maquina": unidad["nombre"], "cuartel": geo["nombre"],
                                        "labor": labor, "tipo": alarma, "ha": round(area_trabajada_ha, 2),
                                        "temporada": temporada_de_clave(clave)})
                else:
                    print(
                        f"  [sin avance nuevo] {fecha_str} - {unidad['nombre']} ({clave}) - {geo['nombre']}: "
                        f"{n_puntos} puntos, {len(hileras)} hileras conocidas, {resumen_avance}"
                    )
                guardar_estado(unidad["id"], geo["nombre"], clave, *estado[k])

            def trabaja_hileras(puntos_geo, clave_base):
                """Repaso (regla del usuario 22-oct-2026): al menos
                MINIMO_PASADAS_REPASO pasadas del dia, en hileras distintas una
                al lado de la otra, van por hileras YA PASADAS esa temporada (por
                cualquier maquina de la labor). Si van por hileras nuevas es
                terminar el trabajo (ej. las saltadas de un patron ancho) y no
                es repaso; pasadas por la misma linea son un traslado."""
                ref0 = geo["contorno"][0]
                hileras_prueba = []
                procesar_puntos(puntos_geo, ref0, hileras_prueba, [], fecha_str)
                hoy, _ = filtrar_hileras_regulares(hileras_prueba)
                if len(hoy) < MINIMO_PASADAS_REPASO:
                    return False
                # Hileras ya pasadas esa temporada, en el mismo sistema de metros.
                base = []
                for u in UNIDADES:
                    if not con_memoria(u, geo, clave_base):
                        continue
                    ref_u, hs_u, _ = estado_de(u, geo, clave_base)
                    if ref_u is None:
                        continue
                    for h in filtrar_hileras_regulares(hs_u)[0]:
                        a = punto_a_metros(metros_a_punto((h.origen[0] + h.direccion[0] * h.min_proy,
                                                           h.origen[1] + h.direccion[1] * h.min_proy), ref_u), ref0)
                        b = punto_a_metros(metros_a_punto((h.origen[0] + h.direccion[0] * h.max_proy,
                                                           h.origen[1] + h.direccion[1] * h.max_proy), ref_u), ref0)
                        largo = math.hypot(b[0] - a[0], b[1] - a[1])
                        if largo >= 1:
                            base.append((a, ((b[0] - a[0]) / largo, (b[1] - a[1]) / largo), largo))
                coinciden = []
                for h in hoy:
                    medio = (h.origen[0] + h.direccion[0] * (h.min_proy + h.max_proy) / 2,
                             h.origen[1] + h.direccion[1] * (h.min_proy + h.max_proy) / 2)
                    for a, d, largo in base:
                        paralelo = abs(h.direccion[0] * d[0] + h.direccion[1] * d[1]) >= math.cos(math.radians(TOLERANCIA_ANGULO_GRADOS))
                        rel = (medio[0] - a[0], medio[1] - a[1])
                        lateral = abs(rel[0] * -d[1] + rel[1] * d[0])
                        a_lo_largo = rel[0] * d[0] + rel[1] * d[1]
                        if paralelo and lateral < TOLERANCIA_MISMA_HILERA_M and -10 <= a_lo_largo <= largo + 10:
                            coinciden.append(h)
                            break
                if len(coinciden) < MINIMO_PASADAS_REPASO:
                    return False
                ref = hilera_referencia(coinciden)
                laterales = sorted((h.origen[0] - ref.origen[0]) * -ref.direccion[1]
                                   + (h.origen[1] - ref.origen[1]) * ref.direccion[0] for h in coinciden)
                lineas = 1 + sum(1 for a, b in zip(laterales, laterales[1:]) if b - a >= TOLERANCIA_MISMA_HILERA_M)
                return lineas >= MINIMO_PASADAS_REPASO

            campo = raiz_campo(geo["nombre"])
            for _, unidad, puntos_geo in sorted(entradas[geo["nombre"]], key=lambda e: e[0]):
                labor = labor_del_dia(unidad, dia.date() if hasattr(dia, "date") else dia, campo)
                fecha_dia = dia.date() if hasattr(dia, "date") else dia
                clave = clave_labor(labor, fecha_dia, unidad)
                alarma = None
                if labor == LABOR_REVISAR:
                    alarma = "Revisar labor"
                elif labor != LABOR_CON_PASADAS and not en_temporada(labor, fecha_dia):
                    alarma = "Fuera de temporada"
                if labor not in (LABOR_CON_PASADAS, LABOR_REVISAR) + LABORES_SIN_REPASO:
                    # Labor repetida en la temporada: el cuartel ya estaba completo
                    # (antes de hoy) y hoy trabaja de verdad sus hileras -> REPASO.
                    base_avance = estado_avance_de(estado_avance, geo["nombre"], clave)
                    if base_avance["max_fraccion"] >= 1.0 and base_avance.get("fecha_completo", fecha_str) < fecha_str:
                        # Recoleccion despues de un repaso de remecido en el cuartel
                        # (posterior a completar la recoleccion): repaso real.
                        remecido = estado_avance.get(clave_avance(geo["nombre"], clave_labor("Remecido de suelo", fecha_dia))) or {}
                        tras_remecido = (labor in LABORES_RECOLECCION and remecido.get("fecha_ultimo_repaso")
                                         and base_avance.get("fecha_completo", fecha_str) < remecido["fecha_ultimo_repaso"] <= fecha_str)
                        if not tras_remecido and not trabaja_hileras(puntos_geo, clave):
                            # Hileras nuevas (terminar el trabajo, ej. las saltadas de un patron
                            # ancho) o solo cruza: sigue en la temporada, sin sumar mas alla del 100 %.
                            print(f"  [no es repaso: hileras nuevas o solo cruza] {fecha_str} - {unidad['nombre']} - {geo['nombre']}")
                        else:
                            n = base_avance.get("repasos", 0) or 1
                            while estado_avance_de(estado_avance, geo["nombre"], clave + f"|repaso{n}").get(
                                    "fecha_completo", fecha_str) < fecha_str:
                                n += 1
                            base_avance["repasos"] = n
                            if labor == "Remecido de suelo":
                                base_avance["fecha_ultimo_repaso"] = fecha_str
                            clave = clave + f"|repaso{n}"
                            alarma = "Repaso" + (f" ({alarma.lower()})" if alarma else "")
                referencia, hileras, _ = estado_de(unidad, geo, clave)
                if referencia is None:
                    referencia = puntos_geo[0]["punto"]
                    estado[(unidad["id"], geo["nombre"], clave)][0] = referencia
                ids_antes = {h.id for h in hileras}
                tramos_hoy = []

                hileras_tocadas_hoy = procesar_puntos(
                    puntos_geo, referencia, hileras, descartados[unidad["id"]], fecha_str, tramos_hoy
                )
                if not hileras_tocadas_hoy:
                    guardar_estado(unidad["id"], geo["nombre"], clave, *estado[(unidad["id"], geo["nombre"], clave)])
                    continue
                marcas.pop((unidad["id"], geo["nombre"], clave), None)
                cobertura.pop((geo["nombre"], clave), None)
                if clave == LABOR_CON_PASADAS:
                    # Se procesa al final, con todas las barredoras del dia juntas.
                    barrido_hoy.append((unidad, tramos_hoy, hileras, ids_antes, len(puntos_geo)))
                    continue
                fraccion = fraccion_trabajada(geo, cobertura_actual(geo, clave))
                if labor == LABOR_REVISAR:
                    # Se calcula y se avisa, pero no suma a ningun avance ni al
                    # historial hasta que el usuario diga cual fue la labor.
                    rev = estado_avance_de(estado_avance, geo["nombre"], clave)
                    nuevo_ha = max(0.0, fraccion - rev["max_fraccion"]) * geo["area_ha"]
                    rev["max_fraccion"] = max(rev["max_fraccion"], fraccion)
                    guardar_estado(unidad["id"], geo["nombre"], clave, *estado[(unidad["id"], geo["nombre"], clave)])
                    if round(nuevo_ha, 2) > 0:
                        ALARMAS.append({"fecha": fecha_str, "maquina": unidad["nombre"], "cuartel": geo["nombre"],
                                        "labor": LABOR_REVISAR, "tipo": "Revisar labor", "ha": round(nuevo_ha, 2),
                                        "temporada": temporada_de_clave(clave), "no_suma": True})
                    continue
                # El avance nunca baja: solo se acredita lo que supera el maximo.
                avance = estado_avance_de(estado_avance, geo["nombre"], clave)
                if fraccion >= UMBRAL_CIERRE_PORCENTAJE:
                    # Cuartel completo: se cuenta su area total; la diferencia
                    # se acredita el dia en que se completo (regla del usuario).
                    fraccion = 1.0
                    avance.setdefault("fecha_completo", fecha_str)
                area_trabajada_ha = max(0.0, fraccion - avance["max_fraccion"]) * geo["area_ha"]
                avance["max_fraccion"] = max(avance["max_fraccion"], fraccion)
                registrar(unidad, clave, hileras, ids_antes, len(puntos_geo), area_trabajada_ha,
                          f"avance {avance['max_fraccion'] * 100:.1f}%", alarma)

            if barrido_hoy:
                avance = estado_avance_de(estado_avance, geo["nombre"], LABOR_CON_PASADAS)
                todos = [t for _, tramos, _, _, _ in barrido_hoy for t in tramos]
                area_total_ha = avanzar_pasadas(geo, avance, todos)
                resumen = (f"{len(avance['pasadas'])} pasadas completas, "
                           f"en curso {avance['fraccion_en_curso'] * 100:.1f}%")
                # Las hectareas barridas del dia se reparten segun los metros barridos por cada una.
                def metros(tramos):
                    return sum(math.hypot(*punto_a_metros(t[2], t[1])) for t in tramos)
                total_metros = sum(metros(tr) for _, tr, _, _, _ in barrido_hoy) or 1.0
                for unidad, tramos, hileras, ids_antes, n_puntos in barrido_hoy:
                    registrar(unidad, LABOR_CON_PASADAS, hileras, ids_antes, n_puntos,
                              area_total_ha * metros(tramos) / total_metros, resumen)

        dia += timedelta(days=1)
    ESTILOS_CAMPO_REFERENCIA.clear()
    ESTILOS_CAMPO_REFERENCIA.update(ESTILOS_CAMPO)

    # Incluye tambien los cuarteles trabajados antes de este periodo (memoria),
    # para que sigan apareciendo en los mapas y en la geometria de la web.
    # {(geocerca, clave): (referencia, hileras, area)} por maquina.
    resultado_por_unidad = []
    for unidad in UNIDADES:
        hileras_por_geocerca = {}
        for geo in geocercas:
            for clave in claves_de(unidad["id"], geo["nombre"]):
                referencia, hileras, area_acreditada_ha = estado_de(unidad, geo, clave)
                if referencia is not None and hileras:
                    hileras_por_geocerca[(geo["nombre"], clave)] = (referencia, hileras, area_acreditada_ha)
        resultado_por_unidad.append((unidad["nombre"], hileras_por_geocerca, descartados[unidad["id"]]))

    return pd.DataFrame(filas_resumen), pd.DataFrame(filas_detalle), resultado_por_unidad, diagnostico, extra


def primer_mensaje(sid, unit_id, desde, hasta):
    """Hora (unix) del primer mensaje GPS de la unidad en el intervalo, o
    None. Solo lectura: pide un unico mensaje."""
    params = json.dumps({
        "itemId": unit_id,
        "timeFrom": int(desde.replace(tzinfo=timezone.utc).timestamp()),
        "timeTo": int(hasta.replace(tzinfo=timezone.utc).timestamp()),
        "flags": 0, "flagsMask": 0, "loadCount": 1,
    })
    r = requests.get(
        f"{WIALON_HOST}/wialon/ajax.html",
        params={"svc": "messages/load_interval", "params": params, "sid": sid},
        timeout=60,
    )
    mensajes = r.json().get("messages", []) if r.ok else []
    return mensajes[0].get("t") if mensajes else None


def diagnostico_wialon(sid):
    """Imprime todas las geocercas poligono y, por maquina, la primera
    fecha con datos GPS desde el 2026-01-01 (y si hay datos antes)."""
    geocercas = obtener_geocercas(sid, filtrar=False)
    print(f"DIAG geocercas poligono en Wialon: {len(geocercas)}")
    for g in sorted(geocercas, key=lambda g: g["nombre"].lower()):
        ancho = (g["bbox"][2] - g["bbox"][0]) * 111320.0 * math.cos(math.radians(g["bbox"][1]))
        alto = (g["bbox"][3] - g["bbox"][1]) * METROS_POR_GRADO_LAT
        print(f"DIAG geocerca | {g['nombre']} | {g['area_ha']:.2f} ha | {g['vertices']} vertices | "
              f"{ancho:.0f} x {alto:.0f} m")

    inicio = datetime(2026, 1, 1)
    ahora = datetime.utcnow()
    for unidad in UNIDADES:
        t = primer_mensaje(sid, unidad["id"], inicio, ahora)
        t_antes = primer_mensaje(sid, unidad["id"], datetime(2025, 12, 1), inicio)
        primera = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d") if t else "sin datos"
        print(f"DIAG unidad | {unidad['nombre']} | primer dato 2026: {primera} | "
              f"datos en dic-2025: {'si' if t_antes else 'no'}")


def obtener_unidades_wialon(sid):
    """Todas las unidades visibles en Wialon (solo lectura): [(id, nombre)]."""
    params = json.dumps({
        "spec": {"itemsType": "avl_unit", "propName": "sys_name", "propValueMask": "*", "sortType": "sys_name"},
        "force": 1, "flags": 1, "from": 0, "to": 0,
    })
    r = requests.get(f"{WIALON_HOST}/wialon/ajax.html",
                     params={"svc": "core/search_items", "params": params, "sid": sid}, timeout=60)
    return [(item["id"], item.get("nm", "")) for item in r.json().get("items", [])]


def tramos_a_hileras(geo, tramos):
    """Convierte tramos [(hora, (lon, lat) inicio, (lon, lat) fin)] en hileras
    en metros respecto del primer punto del contorno de la geocerca."""
    referencia = geo["contorno"][0]
    hileras = []
    for _, p_ini, p_fin in tramos:
        (x0, y0), (x1, y1) = punto_a_metros(p_ini, referencia), punto_a_metros(p_fin, referencia)
        largo = math.hypot(x1 - x0, y1 - y0)
        if largo >= LARGO_MINIMO_TRAMO_M:
            hileras.append(Hilera(0, (x0, y0), ((x1 - x0) / largo, (y1 - y0) / largo), 0, largo))
    return hileras


def celdas_de_tramos(geo, tramos):
    """Celdas cubiertas por los tramos, con las mismas reglas que el resto
    (tramos cruzados y pasadas aisladas no cuentan)."""
    return celdas_trabajadas(geo, [(geo["contorno"][0], tramos_a_hileras(geo, tramos))])


def fraccion_de_tramos(geo, tramos):
    return fraccion_trabajada(geo, celdas_de_tramos(geo, tramos)) if tramos else 0.0


def avanzar_pasadas(geo, estado, nuevos_tramos):
    """
    Pasadas completas de barrido (todas las barredoras juntas). `estado`:
    {"pasadas": [[inicio, fin], ...], "hora_cierre", "tramos_ultima": [...],
    "en_curso": [...], "fraccion_en_curso"}. Reglas:
      - Una pasada se cierra cuando entre todas las barredoras cubren el
        umbral de cierre (95 %) de la geocerca.
      - Lo que sigan barriendo ese mismo dia (hora de Chile) sigue siendo esa
        pasada (terminar el 5 % restante).
      - La pasada nueva empieza cuando vuelven otro dia.
      - Excepcion: si el mismo dia, ya cerrada la pasada, vuelven a barrer
        el cuartel (lo barrido despues del cierre cubre por si solo al menos
        FRACCION_REPASO_MISMO_DIA del cuartel), eso es una pasada nueva.
      - Una pasada (tambien un repaso) solo empieza con un dia de trabajo
        (FRACCION_MINIMA_DIA_TRABAJO); los tramos sueltos quedan pendientes.
      - Mas de DIAS_VENCE_PASADA dias sin barrer: la pasada abierta se cierra
        como incompleta y el proximo dia de trabajo empieza una nueva.
    Cuando la pasada en curso cubre el umbral de cierre (95 %) se cuenta como
    completa y la siguiente empieza desde cero.
    Devuelve las hectareas barridas nuevas (una pasada completa cuenta el
    area entera).
    """
    estado.setdefault("tramos_ultima", [])
    fraccion_antes = estado.get("fraccion_en_curso", 0.0)
    completadas = 0
    pendientes = sorted(nuevos_tramos, key=lambda t: t[0])
    if pendientes:
        dia_nuevo = dia_local(pendientes[0][0])
        if estado["en_curso"] and (dia_nuevo - dia_local(max(t[0] for t in estado["en_curso"]))).days > DIAS_VENCE_PASADA:
            # Mas de 30 dias sin barrer: la pasada abierta queda incompleta.
            estado.setdefault("incompletas", []).append(
                [estado["en_curso"][0][0], max(t[0] for t in estado["en_curso"]), round(fraccion_antes, 3)])
            estado["en_curso"], estado["fraccion_en_curso"], fraccion_antes = [], 0.0, 0.0
        sueltas = [t for t in estado.get("sueltas", []) if (dia_nuevo - dia_local(t[0])).days <= DIAS_VENCE_PASADA]
        cierre_hoy = bool(estado["tramos_ultima"]) and dia_local(
            estado.get("hora_cierre") or estado["pasadas"][-1][1]) == dia_nuevo
        if not estado["en_curso"] and not cierre_hoy:
            if fraccion_de_tramos(geo, pendientes) < FRACCION_MINIMA_DIA_TRABAJO:
                # No es un dia de trabajo: no empieza una pasada (ni un repaso).
                estado["sueltas"] = sueltas + pendientes
                return 0.0
            pendientes = sorted(sueltas + pendientes, key=lambda t: t[0])
            sueltas = []
        estado["sueltas"] = sueltas
    while pendientes:
        if not estado["en_curso"] and estado["tramos_ultima"]:
            dia_cierre = dia_local(estado.get("hora_cierre") or estado["pasadas"][-1][1])
            mismo_dia = [t for t in pendientes if dia_local(t[0]) == dia_cierre]
            if mismo_dia:
                pendientes = pendientes[len(mismo_dia):]
                despues_cierre = estado.get("despues_cierre", []) + mismo_dia
                if fraccion_de_tramos(geo, despues_cierre) >= FRACCION_REPASO_MISMO_DIA:
                    # Repaso el mismo dia: lo barrido despues del cierre es una pasada nueva.
                    # Los tramos de despues del cierre estan al final de la pasada cerrada.
                    n_previos = len(estado.get("despues_cierre", []))
                    if n_previos:
                        estado["tramos_ultima"] = estado["tramos_ultima"][:-n_previos]
                    estado["despues_cierre"] = []
                    estado["en_curso"] = []
                    pendientes = despues_cierre + pendientes
                else:
                    # Terminar la pasada ya cerrada (el 5 % restante).
                    estado["tramos_ultima"] += mismo_dia
                    estado["despues_cierre"] = despues_cierre
                    estado["pasadas"][-1][1] = mismo_dia[-1][0]
                    if not pendientes:
                        break
            estado["despues_cierre"] = []
            if not pendientes:
                break
        en_curso = estado["en_curso"]
        if fraccion_de_tramos(geo, en_curso + pendientes) < UMBRAL_CIERRE_PORCENTAJE:
            estado["en_curso"] = en_curso + pendientes
            break
        # Busca el primer tramo con el que la pasada llega al umbral.
        bajo, alto = 1, len(pendientes)
        while bajo < alto:
            medio = (bajo + alto) // 2
            if fraccion_de_tramos(geo, en_curso + pendientes[:medio]) >= UMBRAL_CIERRE_PORCENTAJE:
                alto = medio
            else:
                bajo = medio + 1
        tramos_pasada = en_curso + pendientes[:bajo]
        estado["pasadas"].append([tramos_pasada[0][0], tramos_pasada[-1][0]])
        estado["hora_cierre"] = tramos_pasada[-1][0]
        estado["despues_cierre"] = []
        estado["tramos_ultima"] = tramos_pasada
        estado["en_curso"] = []
        pendientes = pendientes[bajo:]
        completadas += 1
    estado["fraccion_en_curso"] = fraccion_de_tramos(geo, estado["en_curso"])
    return max(0.0, completadas - fraccion_antes + estado["fraccion_en_curso"]) * geo["area_ha"]


def contar_pasadas_completas(geo, tramos):
    """Pasadas completas de una lista cronologica de tramos (para pruebas)."""
    estado = {"pasadas": [], "tramos_ultima": [], "en_curso": [], "fraccion_en_curso": 0.0}
    avanzar_pasadas(geo, estado, tramos)
    return [tuple(p) for p in estado["pasadas"]], estado["fraccion_en_curso"]


def prueba_pasadas(sid, nombre):
    """Cuenta las pasadas completas en el periodo (solo lectura). `nombre` es
    una maquina o una labor (ej. "Barrido": todas las barredoras juntas)."""
    unidades = [u for u in UNIDADES if u["nombre"] == nombre or u.get("labor") == nombre]
    desde = datetime.strptime(os.environ.get("PRUEBA_DESDE", "") or "2026-01-01", "%Y-%m-%d")
    hasta = datetime.strptime(os.environ.get("PRUEBA_HASTA", "") or
                              (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%d"), "%Y-%m-%d")
    print(f"DIAG prueba de pasadas: {len(unidades)} maquinas, {desde:%Y-%m-%d} a {hasta:%Y-%m-%d}")
    geocercas = obtener_geocercas(sid)
    indice = indice_geocercas(geocercas)
    por_geocerca = {}  # nombre_geo -> {unit_id: [puntos]}
    for unidad in unidades:
        dia = desde
        while dia <= hasta:
            mensajes = obtener_mensajes(sid, unidad["id"], dia)
            puntos = [{"punto": (m["pos"]["x"], m["pos"]["y"]), "t": m.get("t")} for m in mensajes if m.get("pos")]
            for nombre_geo, puntos_geo in repartir_puntos_por_geocerca(puntos, indice).items():
                if len(puntos_geo) >= MINIMO_PUNTOS_EN_GEOCERCA:
                    por_geocerca.setdefault(nombre_geo, {}).setdefault(unidad["id"], []).extend(puntos_geo)
            dia += timedelta(days=1)
    geos = {g["nombre"]: g for g in geocercas}
    volcado = {}  # tramos por geocerca, para probar reglas sin volver a descargar
    for nombre_geo, por_unidad in sorted(por_geocerca.items()):
        geo = geos[nombre_geo]
        referencia = geo["contorno"][0]
        segmentos = []
        for puntos_unidad in por_unidad.values():  # los tramos se segmentan por maquina
            for seg in segmentar_pasadas(sorted(puntos_unidad, key=lambda p: p["t"] or 0)):
                seg_m = [punto_a_metros(p["punto"], referencia) for p in seg]
                if velocidad_kmh_segmento(seg, seg_m) <= VELOCIDAD_MAXIMA_TRABAJO_KMH:
                    segmentos.append((seg[0]["t"] or 0, seg[0]["punto"], seg[-1]["punto"]))
        segmentos.sort(key=lambda s: s[0])
        puntos_geo = [p for pu in por_unidad.values() for p in pu]
        volcado[nombre_geo] = {"contorno": geo["contorno"], "area_ha": geo["area_ha"], "tramos": segmentos}
        estado = {"pasadas": [], "tramos_ultima": [], "en_curso": [], "fraccion_en_curso": 0.0}
        por_dia = {}
        for tramo in segmentos:
            por_dia.setdefault(dia_local(tramo[0]), []).append(tramo)
        for dia_tramos in sorted(por_dia):
            avanzar_pasadas(geo, estado, por_dia[dia_tramos])
        pasadas, en_curso = estado["pasadas"], estado["fraccion_en_curso"]
        fechas = lambda t: dia_local(t).isoformat()
        detalle = "; ".join(f"pasada {i + 1}: {fechas(a)} a {fechas(b)}" for i, (a, b) in enumerate(pasadas))
        dias = sorted({fechas(p["t"]) for p in puntos_geo if p["t"]})
        print(f"DIAG pasadas | {nombre_geo} | {geo['area_ha']:.2f} ha | maquinas: {len(por_unidad)} | dias con puntos: {len(dias)} "
              f"({dias[0]} a {dias[-1]}) | pasadas completas: {len(pasadas)} | en curso: {en_curso * 100:.0f}% | {detalle}")
    with open(os.environ.get("RUTA_TRAMOS_DIAGNOSTICO", "tramos_diagnostico.json"), "w", encoding="utf-8") as f:
        json.dump(volcado, f)


def info_unidad(sid, nombre):
    """Ficha de una unidad en Wialon (solo lectura): nombre, id, IMEI y tipo
    de equipo GPS, ultimo mensaje."""
    unidad = next(u for u in UNIDADES if u["nombre"] == nombre)
    r = requests.get(f"{WIALON_HOST}/wialon/ajax.html", params={
        "svc": "core/search_item", "params": json.dumps({"id": unidad["id"], "flags": 0x1 | 0x100 | 0x400}),
        "sid": sid}, timeout=60).json().get("item", {})
    tipo = ""
    if r.get("hw"):
        tipos = requests.get(f"{WIALON_HOST}/wialon/ajax.html", params={
            "svc": "core/get_hw_types", "params": json.dumps({"filterType": "id", "filterValue": [r["hw"]], "includeType": True}),
            "sid": sid}, timeout=60).json()
        tipo = tipos[0].get("name", "") if isinstance(tipos, list) and tipos else ""
    ultimo = r.get("lmsg") or {}
    print(f"DIAG unidad | nombre: {r.get('nm')} | id: {r.get('id')} | IMEI/identificador: {r.get('uid')} | "
          f"identificador 2: {r.get('uid2') or '-'} | tipo de equipo: {tipo or r.get('hw')} | "
          f"ultimo mensaje: {datetime.fromtimestamp(ultimo['t'], ZONA_HORARIA):%Y-%m-%d %H:%M} " if ultimo.get('t') else
          f"DIAG unidad | nombre: {r.get('nm')} | id: {r.get('id')} | IMEI/identificador: {r.get('uid')} | tipo de equipo: {tipo or r.get('hw')}")


def prueba_casos(sid):
    """
    Descarga (solo lectura) el GPS de casos puntuales para revisarlos:
    PRUEBA_CASOS = "maquina|AAAA-MM-DD|texto de geocerca;...". Guarda en
    casos_diagnostico.json los puntos del dia de cada maquina y las geocercas
    cuyo nombre contiene el texto (sin tildes ni mayusculas) o por donde paso.
    """
    normalizar = lambda t: unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    if os.environ["PRUEBA_CASOS"].strip().lower() == "flota":
        # Ultimo mensaje GPS de cada maquina (solo lectura), con la geocerca donde esta.
        params = json.dumps({
            "spec": {"itemsType": "avl_unit", "propName": "sys_name", "propValueMask": "*", "sortType": "sys_name"},
            "force": 1, "flags": 0x1 | 0x400, "from": 0, "to": 0,
        })
        items = requests.get(f"{WIALON_HOST}/wialon/ajax.html",
                             params={"svc": "core/search_items", "params": params, "sid": sid}, timeout=60).json().get("items", [])
        todas = obtener_geocercas(sid, filtrar=False)
        salida = []
        for item in items:
            pos = item.get("pos") or {}
            ultimo = (item.get("lmsg") or {}).get("t")
            punto = (pos.get("x"), pos.get("y")) if pos.get("x") is not None else None
            dentro = [g["nombre"] for g in todas if punto and g["bbox"][0] <= punto[0] <= g["bbox"][2]
                      and g["bbox"][1] <= punto[1] <= g["bbox"][3] and punto_en_poligono(punto, g["contorno"])]
            salida.append({"id": item["id"], "nombre": item.get("nm", ""), "ultimo_mensaje": ultimo,
                           "lon": punto[0] if punto else None, "lat": punto[1] if punto else None,
                           "velocidad": pos.get("s"), "geocercas": dentro})
        print(f"DIAG flota: {len(salida)} unidades")
        with open("casos_diagnostico.json", "w", encoding="utf-8") as f:
            json.dump(salida, f, ensure_ascii=False)
        return
    if os.environ["PRUEBA_CASOS"].strip().lower() == "geocercas":
        # Todas las geocercas de Wialon, sin filtrar, marcando las excluidas hoy.
        todas = obtener_geocercas(sid, filtrar=False)
        print(f"DIAG geocercas: {len(todas)} poligonos, {sum(geocerca_excluida(g['nombre']) for g in todas)} excluidos")
        with open("casos_diagnostico.json", "w", encoding="utf-8") as f:
            json.dump([{**{k: g[k] for k in ("nombre", "contorno", "area_ha", "bbox", "id_wialon")},
                        "excluida": geocerca_excluida(g["nombre"])} for g in todas], f, ensure_ascii=False)
        return
    geocercas = obtener_geocercas(sid)
    indice = indice_geocercas(geocercas)
    salida = []
    for caso in os.environ["PRUEBA_CASOS"].split(";"):
        maquina, fecha, texto = [x.strip() for x in caso.split("|")]
        unidad = next(u for u in UNIDADES if normalizar(u["nombre"]).startswith(normalizar(maquina)))
        dia = datetime.strptime(fecha, "%Y-%m-%d")
        mensajes = [m for m in obtener_mensajes(sid, unidad["id"], dia) if m.get("pos")]
        puntos = [{"punto": (m["pos"]["x"], m["pos"]["y"]), "t": m.get("t")} for m in mensajes]
        por_geo = repartir_puntos_por_geocerca(puntos, indice)
        nombres = {g["nombre"] for g in geocercas if normalizar(texto) in normalizar(g["nombre"])} | set(por_geo)
        print(f"DIAG caso | {unidad['nombre']} | {fecha} | {len(puntos)} puntos | geocercas con '{texto}': "
              f"{sorted(n for n in nombres if normalizar(texto) in normalizar(n))} | geocercas recorridas: "
              f"{ {n: len(v) for n, v in por_geo.items()} }")
        salida.append({"maquina": unidad["nombre"], "id": unidad["id"], "labor": labor_de(unidad), "fecha": fecha,
                       "texto": texto, "puntos": [[p["punto"][0], p["punto"][1], p["t"]] for p in puntos],
                       # velocidad (km/h) y satelites que informa el propio equipo GPS
                       "equipo": [[m["pos"].get("s"), m["pos"].get("sc")] for m in mensajes],
                       "geocercas": [{k: g[k] for k in ("nombre", "contorno", "area_ha", "bbox", "id_wialon")}
                                     for g in geocercas if g["nombre"] in nombres]})
    with open("casos_diagnostico.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False)


def prueba_estado_y_geocerca_nueva(sid):
    """
    Prueba (solo lectura; nada se guarda en el repositorio):
      - PRUEBA_ESTADO=1: panel de maquinas del dia FECHA_FIN.
      - PRUEBA_GEOCERCA_NUEVA=<nombre>: hace de cuenta que esa geocerca no
        existia: muestra el trabajo que habria salido como alerta, la calcula
        como geocerca nueva con los ultimos DIAS_GEOCERCA_NUEVA dias y verifica
        que esas alertas se resuelven.
    """
    import tempfile
    temporal = tempfile.mkdtemp()
    globals()["CARPETA_MEMORIA"] = temporal
    globals()["RUTA_ESTADO_AVANCE"] = os.path.join(temporal, "_avance_por_labor.json")
    geocercas = obtener_geocercas(sid)
    patio = next((g for g in obtener_geocercas(sid, filtrar=False)
                  if g["nombre"].strip().lower() == GEOCERCA_PATIO.strip().lower()), None)
    print(f"DIAG patio: {patio['nombre'] if patio else 'NO ENCONTRADO'}")
    nombre_nueva = os.environ.get("PRUEBA_GEOCERCA_NUEVA", "").strip()
    nueva = next((g for g in geocercas if g["nombre"] == nombre_nueva), None)
    fin = FECHA_FIN
    if nueva is None:
        _, _, _, _, extra = generar_reporte(sid, [], {}, FECHA_INICIO, fin, geocercas, patio)
        with open("alertas_diagnostico.json", "w", encoding="utf-8") as f:
            json.dump({"fecha": fin.strftime("%Y-%m-%d"), "en_patio": extra["en_patio"],
                       "con_datos": extra["con_datos"], "alertas": extra["alertas"]}, f, ensure_ascii=False)
    else:
        sin_nueva = [g for g in geocercas if g is not nueva]
        inicio = fin - timedelta(days=DIAS_GEOCERCA_NUEVA - 1)
        estado_avance = {}
        _, _, res, _, extra = generar_reporte(sid, [nueva], estado_avance, inicio, fin, sin_nueva, patio)
    print(f"DIAG estado {fin:%Y-%m-%d} | en patio ({len(extra['en_patio'])} de {len(extra['con_datos'])} con datos): "
          f"{', '.join(sorted(extra['en_patio']))}")
    for a in sorted(extra["alertas"], key=lambda a: (a["fecha"], a["maquina"])):
        dentro = nueva is not None and alerta_resuelta(a, [nueva])
        print(f"DIAG alerta | {a['fecha']} | {a['maquina']} | {a['labor']} | {a['horas']} h | {a['pasadas']} pasadas | "
              f"~{a['ha_aprox']} ha | {a['mapa']} | {'DENTRO DE ' + nombre_nueva if dentro else ''}")
    if nueva is not None:
        avance = avance_total_por_geocerca(res, [nueva], estado_avance)
        for labor, info in avance.get(nueva["nombre"], {}).get("labores", {}).items():
            print(f"DIAG geocerca nueva | {nueva['nombre']} | {labor} | {info.get('trabajado_ha', 0):.2f} ha | "
                  f"{info.get('porcentaje', 0)}% | pasadas {info.get('pasadas_completas', '-')} | maquinas {', '.join(info['maquinas'])}")
        quedan = [a for a in extra["alertas"] if alerta_resuelta(a, [nueva])]
        todas = geocercas + ([patio] if patio else [])
        print(f"DIAG resolucion | alertas dentro de {nueva['nombre']} antes de crearla: {len(quedan)} | "
              f"despues de crearla quedan: {sum(1 for a in quedan if not alerta_resuelta(a, todas))}")


# ---------------------------------------------------------------------------
# Tablero de la flota (corrida liviana cada 4 horas y al final de la diaria)
# ---------------------------------------------------------------------------

DIAS_FLOTA = CONFIG.get("dias_flota", 30)
DIAS_ROJO_FLOTA = CONFIG.get("dias_rojo_flota", 7)
HORAS_SIN_SENAL = CONFIG.get("horas_sin_senal", 24)
# Si es False, las maquinas guardadas en CYH no generan alerta de GPS sin senal.
ALERTA_SIN_SENAL_EN_CYH = CONFIG.get("alerta_sin_senal_en_cyh", True)
GRUPOS_FLOTA = ["Barredora", "Shacker SBS", "Tractor", "Shacker de Suelo", "Shaker", "Recogedora", "Podadora"]
NOMBRES_GRUPOS_FLOTA = ["Barredoras", "Shacker SBS", "Tractores", "Shacker de Suelo", "Shaker Orchard Rite",
                        "Recogedoras", "Podadora", "Otras"]


def orden_flota(nombre):
    """Orden fijo: por tipo y dentro del tipo por numero real; los numeros que
    no son correlativos (ej. Barredora 5497) van al final de su grupo."""
    grupo = next((k for k, p in enumerate(GRUPOS_FLOTA) if nombre.startswith(p)), len(GRUPOS_FLOTA))
    m = re.search(r"\b(\d+)\b", nombre)
    numero = int(m.group(1)) if m else None
    return (grupo, 0 if numero is not None and numero <= 100 else 1, numero or 0, nombre)


def ultimos_mensajes(sid):
    """{id: (hora_unix, lon, lat, horometro)} del ultimo mensaje GPS de cada
    unidad y su contador de horas de motor en Wialon (solo lectura)."""
    params = json.dumps({
        "spec": {"itemsType": "avl_unit", "propName": "sys_name", "propValueMask": "*", "sortType": "sys_name"},
        "force": 1, "flags": 0x1 | 0x400 | 0x2000, "from": 0, "to": 0,
    })
    r = requests.get(f"{WIALON_HOST}/wialon/ajax.html",
                     params={"svc": "core/search_items", "params": params, "sid": sid}, timeout=60)
    data = r.json()
    if isinstance(data, dict) and data.get("error"):
        # Ej. sesion vencida: mejor fallar que publicar el tablero sin datos.
        raise RuntimeError(f"Wialon respondio con error {data['error']} al pedir los ultimos mensajes")
    salida = {}
    for item in data.get("items", []):
        pos = item.get("pos") or {}
        t = (item.get("lmsg") or {}).get("t") or pos.get("t")
        salida[item["id"]] = (t, pos.get("x"), pos.get("y"), item.get("cneh"))
    return salida


def mensajes_entre(sid, unit_id, desde_unix, hasta_unix):
    params = json.dumps({"itemId": unit_id, "timeFrom": int(desde_unix), "timeTo": int(hasta_unix),
                         "flags": 0, "flagsMask": 0, "loadCount": 0xFFFFFFFF})
    r = requests.get(f"{WIALON_HOST}/wialon/ajax.html",
                     params={"svc": "messages/load_interval", "params": params, "sid": sid}, timeout=60)
    mensajes = sorted((m for m in r.json().get("messages", []) if m.get("pos")), key=lambda m: m.get("t") or 0)
    # Sin las posiciones falsas (GPS reiniciado que manda una posicion vieja).
    falsas = marcar_posiciones_falsas(mensajes)
    return [{"punto": (m["pos"]["x"], m["pos"]["y"]), "t": m.get("t")}
            for m, falsa in zip(mensajes, falsas) if not falsa]


# ---------------------------------------------------------------------------
# Posiciones falsas del GPS (pedido del usuario 22-dic-2026). Tractor 13, 21-12:
# a las 06:03 el GPS se reinicio por bateria baja (0 satelites) y cargo una
# posicion vieja de Codegua, a 80 km de Nancagua donde estaba; despues siguio
# mandando ese mismo punto (con satelites) y su odometro (io_16) quedo MAS BAJO
# que antes. Una posicion es falsa si:
#   - salta mas de 2 km desde la ultima buena sin satelites, a una velocidad
#     imposible (> 150 km/h entre los dos mensajes) o con el odometro bajando
#     (sin satelites en el mismo lugar, ej. bajo techo, NO es falsa);
#   - y los mensajes siguientes pegados en ese punto (< 200 m) con el odometro
#     sin pasar el de la ultima buena tambien son falsos.
# Un traslado real en camion manda puntos seguidos con velocidad: no se toca.
# ---------------------------------------------------------------------------
SALTO_FALSO_M = 2000
VELOCIDAD_IMPOSIBLE_KMH = 150
RADIO_POSICION_PEGADA_M = 200
MENSAJES_REVISION_GPS = 200


def odometro_de(mensaje):
    v = (mensaje.get("p") or {}).get("io_16")
    return v if isinstance(v, (int, float)) else None


def distancia_m(a, b):
    """Metros entre dos puntos (lon, lat)."""
    return math.hypot(*punto_a_metros(a, b))


def marcar_posiciones_falsas(mensajes, bueno=None):
    """Lista de True/False (True = posicion falsa) para mensajes de Wialon en
    orden de hora. bueno: ultimo mensaje bueno conocido antes de estos."""
    salida = []
    pegado = None
    for m in mensajes:
        pos = m.get("pos") or {}
        punto = (pos.get("x"), pos.get("y"))
        if punto[0] is None or punto[1] is None:
            salida.append(False)
            continue
        odo = odometro_de(m)
        odo_bueno = odometro_de(bueno) if bueno else None
        sin_satelites = (pos.get("sc") or 0) == 0
        falsa = False
        if pegado is not None and distancia_m(punto, pegado) < RADIO_POSICION_PEGADA_M \
                and (odo is None or odo_bueno is None or odo <= odo_bueno):
            falsa = True
        elif bueno is not None:
            pb = (bueno["pos"]["x"], bueno["pos"]["y"])
            d = distancia_m(punto, pb)
            dt = max(1, (m.get("t") or 0) - (bueno.get("t") or 0))
            if d > SALTO_FALSO_M and (sin_satelites or d / dt * 3.6 > VELOCIDAD_IMPOSIBLE_KMH
                                      or (odo is not None and odo_bueno is not None and odo < odo_bueno)):
                falsa = True
        if falsa:
            if pegado is None:
                pegado = punto
        else:
            pegado = None
            # Sin satelites en el mismo lugar (bajo techo): el mensaje queda, pero no
            # pasa a ser la ultima posicion buena.
            if not sin_satelites or bueno is None:
                bueno = m
        salida.append(falsa)
    return salida


def ultimos_mensajes_unidad(sid, unit_id, hasta_unix):
    """Los ultimos MENSAJES_REVISION_GPS mensajes de una unidad (solo lectura)."""
    params = json.dumps({"itemId": unit_id, "lastTime": int(hasta_unix), "lastCount": MENSAJES_REVISION_GPS,
                         "flags": 0, "flagsMask": 0, "loadCount": MENSAJES_REVISION_GPS})
    r = requests.get(f"{WIALON_HOST}/wialon/ajax.html",
                     params={"svc": "messages/load_last", "params": params, "sid": sid}, timeout=60)
    data = r.json()
    if not isinstance(data, dict) or data.get("error"):
        raise RuntimeError(f"Wialon respondio {data} al pedir los ultimos mensajes de {unit_id}")
    return sorted((m for m in data.get("messages", []) if m.get("pos") and m.get("t")), key=lambda m: m["t"])


def revisar_posicion(mensajes, anterior=None):
    """Si la ultima posicion de la unidad es falsa, devuelve el aviso
    gps_dudoso (con la ultima posicion buena); si no, None. anterior: el
    gps_dudoso de la corrida anterior, para seguir reconociendo la posicion
    pegada aunque el salto ya no este entre los ultimos mensajes."""
    if not mensajes:
        return None
    bueno = None
    if anterior and anterior.get("lat") is not None:
        bueno = {"t": anterior.get("t_buena"), "pos": {"x": anterior["lon"], "y": anterior["lat"], "sc": 1},
                 "p": {"io_16": anterior.get("odometro")} if anterior.get("odometro") is not None else {}}
        mensajes = [m for m in mensajes if (m.get("t") or 0) > (anterior.get("t_buena") or 0)]
        if not mensajes:
            return None
    falsas = marcar_posiciones_falsas(mensajes, bueno)
    if not falsas[-1]:
        return None
    k = len(falsas) - 1
    while k > 0 and falsas[k - 1]:
        k -= 1
    primera = mensajes[k]
    ultimo_bueno = next((m for m, f in zip(reversed(mensajes[:k]), reversed(falsas[:k])) if not f), None) or bueno
    desde = anterior["t_desde"] if anterior and k == 0 and anterior.get("t_desde") else primera["t"]
    aviso = {"t_desde": desde, "desde": datetime.fromtimestamp(desde, ZONA_HORARIA).strftime("%d-%m-%Y %H:%M"),
             "lat_falsa": round(mensajes[-1]["pos"]["y"], 7), "lon_falsa": round(mensajes[-1]["pos"]["x"], 7),
             "lat": None, "lon": None, "t_buena": None, "odometro": None}
    if ultimo_bueno is not None:
        aviso.update({"lat": round(ultimo_bueno["pos"]["y"], 7), "lon": round(ultimo_bueno["pos"]["x"], 7),
                      "t_buena": ultimo_bueno.get("t"), "odometro": odometro_de(ultimo_bueno)})
    return aviso


def horas_en_movimiento(puntos):
    """Horas en movimiento (>= VELOCIDAD_MINIMA_MOVIMIENTO_KMH entre puntos,
    intervalos de hasta 10 min), sin unir una visita con la siguiente."""
    segundos = 0.0
    for a, b in zip(puntos, puntos[1:]):
        if b.get("corte"):
            continue
        dt = (b["t"] or 0) - (a["t"] or 0)
        if 0 < dt <= 600 and math.hypot(*punto_a_metros(b["punto"], a["punto"])) / dt * 3.6 >= VELOCIDAD_MINIMA_MOVIMIENTO_KMH:
            segundos += dt
    return segundos / 3600


def lugar_de(punto, geocercas, patio):
    if patio and punto_en_poligono(punto, patio["contorno"]):
        return "CYH"
    for g in geocercas:
        x1, y1, x2, y2 = g["bbox"]
        if x1 <= punto[0] <= x2 and y1 <= punto[1] <= y2 and punto_en_poligono(punto, g["contorno"]):
            return g["nombre"]
    return None


def resumen_dia_flota(puntos, indice, geocercas, patio):
    """Lo que hizo una maquina en un dia: horas en movimiento dentro de cada
    geocerca, donde quedo al final del dia y desde que hora estaba ahi."""
    por_geocerca = repartir_puntos_por_geocerca(puntos, indice)
    horas = {n: round(horas_en_movimiento(p), 2) for n, p in por_geocerca.items()}
    horas = {n: h for n, h in horas.items() if h >= 0.1}
    fin = puntos[-1]
    lugar = lugar_de(fin["punto"], geocercas, patio)
    entrada = fin["t"]
    for p in reversed(puntos):
        if lugar_de(p["punto"], geocercas, patio) != lugar:
            break
        entrada = p["t"]
    movimiento = None
    for a, b in zip(puntos, puntos[1:]):
        dt = (b["t"] or 0) - (a["t"] or 0)
        if dt > 0 and math.hypot(*punto_a_metros(b["punto"], a["punto"])) / dt * 3.6 >= VELOCIDAD_MINIMA_MOVIMIENTO_KMH:
            movimiento = b["t"]
    return {"horas_geocercas": horas, "fin": {"lon": round(fin["punto"][0], 6), "lat": round(fin["punto"][1], 6),
                                              "t": fin["t"], "lugar": lugar},
            "entrada_lugar": entrada, "ultimo_movimiento": movimiento}


MARGEN_SALIDA_PATIO_M = CONFIG.get("margen_salida_patio_m", 300)
ESTADIAS_CYH_GUARDADAS = 20


def distancia_al_patio(punto, patio):
    """Metros desde el punto al borde del patio (0 si esta adentro)."""
    if not patio or punto_en_poligono(punto, patio["contorno"]):
        return 0.0
    c = patio["contorno"]
    mejor = float("inf")
    for a, b in zip(c, c[1:] + c[:1]):
        ax, ay = punto_a_metros(a, punto)
        bx, by = punto_a_metros(b, punto)
        dx, dy = bx - ax, by - ay
        k = max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
        mejor = min(mejor, math.hypot(ax + k * dx, ay + k * dy))
    return mejor


def salio_del_patio(lugar, punto, patio):
    """Prueba firme de que la maquina salio: esta en una geocerca (campo) o a
    mas de MARGEN_SALIDA_PATIO_M del patio. Un salto del GPS en el borde no cuenta."""
    return lugar not in (None, "CYH") or (punto is not None and distancia_al_patio(punto, patio) > MARGEN_SALIDA_PATIO_M)


def llegada_cyh_ventana(registros, patio):
    """(hora, segura) de la llegada a CYH segun los dias del tablero. segura=False:
    ya estaba en CYH el primer dia que guarda el tablero (llego antes)."""
    desde = None
    for d in reversed(registros):
        if d.get("sin_datos"):
            continue  # GPS dormido en el patio: no corta la estadia
        fin = d.get("fin") or {}
        trabajo = d.get("horas_geocercas") or d.get("sin_geocerca")
        if fin.get("lugar") != "CYH":
            if fin and not trabajo and not salio_del_patio(fin.get("lugar"), (fin["lon"], fin["lat"]), patio):
                continue  # termino el dia junto al patio (salto del GPS): no corta la estadia
            return desde, True
        desde = d["entrada_lugar"]  # llego a CYH ese dia (o ya estaba)
        if trabajo:
            return desde, True  # ese dia trabajo y volvio: la estadia empieza ahi
    return desde, False


def cargar_llegadas_cyh():
    if os.path.exists(RUTA_LLEGADAS_CYH):
        try:
            with open(RUTA_LLEGADAS_CYH, "r", encoding="utf-8") as f:
                datos = json.load(f)
            if isinstance(datos.get("maquinas"), dict):
                datos.setdefault("estadias", {})
                return datos
        except Exception as e:  # archivo danado: se rearma con los 30 dias del tablero
            print(f"ADVERTENCIA: no se pudo leer {RUTA_LLEGADAS_CYH} ({e}); se rearma con los dias del tablero.")
    return {"maquinas": {}, "estadias": {}}


def actualizar_llegada_cyh(llegadas, nombre, en_cyh, registros, t_ultimo, punto, lugar, patio, primer_dia):
    """Mantiene la llegada al patio de una maquina. Devuelve el registro abierto o None."""
    abierto = llegadas["maquinas"].get(nombre)

    def cerrar(salida):
        e = dict(abierto, salida=salida)
        llegadas["estadias"][nombre] = (llegadas["estadias"].get(nombre, []) + [e])[-ESTADIAS_CYH_GUARDADAS:]
        llegadas["maquinas"].pop(nombre, None)

    if en_cyh:
        desde, segura = llegada_cyh_ventana(registros, patio)
        if abierto and segura and desde and (abierto.get("llegada") is None or desde > abierto["llegada"] + 3600):
            cerrar(None)  # salio y volvio entre dos corridas: estadia nueva
            abierto = None
        if abierto and abierto.get("fuente") == "gps_aprox" and segura and desde:
            abierto.update(llegada=desde, fuente="gps")  # ya esta el dia en el tablero: hora exacta
        if not abierto:
            if segura and desde:
                abierto = {"llegada": desde, "antes_de": None, "fuente": "gps"}
            elif segura:  # el dia de hoy aun no esta en el tablero: primera posicion vista en CYH
                abierto = {"llegada": t_ultimo, "antes_de": None, "fuente": "gps_aprox"}
            else:  # ya estaba el primer dia del tablero
                abierto = {"llegada": None, "fuente": "gps",
                           "antes_de": datetime.fromtimestamp(desde, ZONA_HORARIA).date().isoformat() if desde else primer_dia}
            llegadas["maquinas"][nombre] = abierto
        if t_ultimo:
            abierto["visto"] = max(abierto.get("visto") or 0, t_ultimo)
        return abierto
    if abierto and t_ultimo and t_ultimo > (abierto.get("visto") or 0) and salio_del_patio(lugar, punto, patio):
        cerrar(t_ultimo)
    return None


def construir_flota(sid, geocercas, patio):
    """Arma docs/datos/flota.json. Los dias completos ya calculados se
    reutilizan; se bajan solo los dias que faltan (la primera vez, 30 dias) y
    el dia de hoy. Las hectareas salen del historial y el trabajo sin geocerca
    de las alertas de la corrida diaria."""
    ahora = time.time()
    hoy = datetime.fromtimestamp(ahora, ZONA_HORARIA).date()
    dias = [hoy - timedelta(days=k) for k in range(DIAS_FLOTA - 1, -1, -1)]
    anterior = {}
    if os.path.exists(RUTA_FLOTA):
        with open(RUTA_FLOTA, "r", encoding="utf-8") as f:
            anterior = {m["nombre"]: m for m in json.load(f).get("maquinas", [])}
    ultimos = ultimos_mensajes(sid)
    indice = indice_geocercas(geocercas)
    referencia_alertas = geocercas + ([patio] if patio else [])
    llegadas = cargar_llegadas_cyh()

    historico = cargar_historico()
    ha_por = {}
    for r in historico:
        if r["fecha"] >= dias[0].isoformat():
            clave = (r["maquina"], r["fecha"])
            ha_por.setdefault(clave, {})
            ha_por[clave][r["cuartel"]] = ha_por[clave].get(r["cuartel"], 0) + r["area_trabajada_ha"]
    alertas = []
    if os.path.exists(RUTA_ESTADO_MAQUINAS):
        with open(RUTA_ESTADO_MAQUINAS, "r", encoding="utf-8") as f:
            alertas = json.load(f).get("alertas", [])
    alertas = [a for a in alertas if a["fecha"] >= dias[0].isoformat() and alerta_visible(a)
               and not alerta_resuelta(a, referencia_alertas)]
    sin_por = {}
    for a in alertas:
        sin_por.setdefault((a["maquina"], a["fecha"]), []).append(
            {"horas": round(a["horas"], 1), "ha": round(a["ha_aprox"], 1), "mapa": a["mapa"]})

    maquinas = []
    descargas = 0
    for unidad in sorted(UNIDADES, key=lambda u: orden_flota(u["nombre"])):
        nombre = unidad["nombre"]
        t_ultimo, lon, lat, horometro = ultimos.get(unidad["id"], (None, None, None, None))
        # Posicion falsa del GPS (reinicio): se usa la ultima posicion buena.
        gps_dudoso = None
        if t_ultimo and ahora - t_ultimo <= DIAS_FLOTA * 86400 and lon is not None:
            try:
                gps_dudoso = revisar_posicion(ultimos_mensajes_unidad(sid, unidad["id"], t_ultimo),
                                              anterior.get(nombre, {}).get("gps_dudoso"))
            except Exception as e:  # sin revision: queda la posicion de Wialon, como antes
                print(f"Aviso: no se pudo revisar la posicion GPS de {nombre}: {e}")
            if gps_dudoso:
                print(f"GPS con dato dudoso: {nombre} desde el {gps_dudoso['desde']} "
                      f"(posicion buena: {gps_dudoso['lat']}, {gps_dudoso['lon']})")
                lat, lon = gps_dudoso["lat"], gps_dudoso["lon"]
        guardados = {d["fecha"]: d for d in anterior.get(nombre, {}).get("dias", []) if d.get("completo")}
        registros = []
        for dia in dias:
            fecha = dia.isoformat()
            inicio = datetime(dia.year, dia.month, dia.day, tzinfo=ZONA_HORARIA).timestamp()
            fin_dia = inicio + 86400
            registro = None
            if fecha in guardados:
                registro = dict(guardados[fecha])
            elif t_ultimo and t_ultimo >= inicio:
                puntos = mensajes_entre(sid, unidad["id"], inicio, min(fin_dia, ahora))
                descargas += 1
                if puntos:
                    registro = {"fecha": fecha, **resumen_dia_flota(puntos, indice, geocercas, patio)}
                elif fin_dia <= ahora and (nombre, fecha) not in ha_por and (nombre, fecha) not in sin_por:
                    # Dia completo sin puntos: se guarda para no volver a bajarlo.
                    registros.append({"fecha": fecha, "sin_datos": True, "completo": True})
                    continue
            if registro is not None and registro.get("sin_datos"):
                registros.append(registro)
                continue
            if registro is None:
                if (nombre, fecha) not in ha_por and (nombre, fecha) not in sin_por:
                    continue  # sin datos ese dia (GPS apagado o sin senal)
                registro = {"fecha": fecha, "horas_geocercas": {}, "fin": None,
                            "entrada_lugar": None, "ultimo_movimiento": None}
            registro["completo"] = fin_dia <= ahora and registro.get("fin") is not None
            registro["ha"] = {g: round(v, 2) for g, v in ha_por.get((nombre, fecha), {}).items()}
            registro["sin_geocerca"] = sin_por.get((nombre, fecha), [])
            registros.append(registro)

        # Estado (en este orden): rojo, amarillo, verde, gris.
        lugar_actual = lugar_de((lon, lat), geocercas, patio) if lon is not None else None
        llegada = actualizar_llegada_cyh(llegadas, nombre, lugar_actual == "CYH", registros, t_ultimo,
                                         (lon, lat) if lon is not None else None, lugar_actual, patio,
                                         dias[0].isoformat())
        sin_senal = t_ultimo is None or ahora - t_ultimo > HORAS_SIN_SENAL * 3600
        recientes = sorted(d["fecha"] for d in registros if d.get("sin_geocerca")
                           and (hoy - date.fromisoformat(d["fecha"])).days < DIAS_ROJO_FLOTA)
        trabajo = [d for d in registros if any(h >= HORAS_MINIMAS_ALERTA for h in d.get("horas_geocercas", {}).values())]
        fmt = lambda t: datetime.fromtimestamp(t, ZONA_HORARIA).strftime("%d-%m-%Y %H:%M")
        if recientes:
            estado = "rojo"
            n = (hoy - date.fromisoformat(recientes[0])).days
            texto = "Sin geocerca desde hoy" if n == 0 else f"Sin geocerca desde hace {n} día{'s' if n != 1 else ''}"
        elif t_ultimo and ahora - t_ultimo > DIAS_FLOTA * 86400:
            estado = "gris"
            texto = f"Sin señal desde el {fmt(t_ultimo)}"
        elif lugar_actual == "CYH":
            estado = "amarillo"
            # Llegada guardada en llegadas_cyh.json (no se pierde a los 30 dias).
            if llegada.get("llegada"):
                texto = f"En CYH desde el {fmt(llegada['llegada'])}"
            else:
                texto = f"En CYH desde antes del {date.fromisoformat(llegada['antes_de']):%d-%m-%Y}"
        elif trabajo and (hoy - date.fromisoformat(trabajo[-1]["fecha"])).days <= 1:
            estado = "verde"
            actuales = {g for g, h in trabajo[-1]["horas_geocercas"].items() if h >= HORAS_MINIMAS_ALERTA}
            desde = trabajo[-1]["fecha"]
            for d in reversed(trabajo):
                if not actuales & set(d["horas_geocercas"]):
                    break
                desde = d["fecha"]
            texto = f"En {', '.join(sorted(actuales))} desde el {date.fromisoformat(desde):%d-%m}"
        else:
            estado = "gris"
            if sin_senal:
                texto = f"Sin señal desde el {fmt(t_ultimo)}" if t_ultimo else "Sin datos GPS"
            else:
                mov = next((d["ultimo_movimiento"] for d in reversed(registros) if d.get("ultimo_movimiento")), None)
                donde = f"en {lugar_actual}" if lugar_actual else "fuera de geocercas"
                texto = f"Detenida {donde} desde el {fmt(mov)}" if mov else f"Detenida {donde}"
        maquinas.append({
            "nombre": nombre, "labor": labor_efectiva(unidad, datetime.now(ZONA_HORARIA).date(), lugar_actual),
            "grupo": NOMBRES_GRUPOS_FLOTA[orden_flota(nombre)[0]],
            "estado": estado, "texto": texto,
            "ultima_conexion": datetime.fromtimestamp(t_ultimo, ZONA_HORARIA).strftime("%d-%m-%Y %H:%M") if t_ultimo else None,
            "ubicacion": lugar_actual or ("Fuera de geocercas" if lon is not None else None),
            "mapa": f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}" if lon is not None else None,
            "sin_senal": sin_senal, "dias": registros,
            # Horometro: contador de horas de motor de la unidad en Wialon.
            "horometro": round(horometro, 1) if horometro else None,
            # Llegada al patio CYH (solo si hoy esta en CYH): t = hora unix; antes_de = llego antes de esa fecha.
            "llegada_cyh": {"t": llegada.get("llegada"), "antes_de": llegada.get("antes_de"),
                            "fuente": llegada.get("fuente")} if llegada else None,
            # GPS reiniciado que manda una posicion vieja: "ubicacion" y "mapa" ya son la ultima buena.
            "gps_dudoso": gps_dudoso,
        })

    sin_senal = []
    for m, unidad in zip(maquinas, sorted(UNIDADES, key=lambda u: orden_flota(u["nombre"]))):
        t_ultimo = ultimos.get(unidad["id"], (None,))[0]
        if not t_ultimo or not (HORAS_SIN_SENAL * 3600 < ahora - t_ultimo <= DIAS_FLOTA * 86400):
            continue
        if m["ubicacion"] == "CYH" and not ALERTA_SIN_SENAL_EN_CYH:
            continue
        sin_senal.append({"maquina": m["nombre"], "labor": m["labor"], "ultima_conexion": m["ultima_conexion"],
                          "ubicacion": m["ubicacion"], "mapa": m["mapa"],
                          "horas": round((ahora - t_ultimo) / 3600)})
    flota = {
        "actualizado": datetime.fromtimestamp(ahora, ZONA_HORARIA).strftime("%d-%m-%Y %H:%M"),
        "horas_sin_senal": HORAS_SIN_SENAL,
        "alertas_sin_senal": sorted(sin_senal, key=lambda a: -a["horas"]),
        "sin_geocerca_30_dias": agrupar_alertas(alertas, hoy.isoformat()),
        "maquinas": maquinas,
        # Contorno del patio CYH: la app reconoce "en CYH" con el GPS al momento (29-oct-2026).
        "patio": [[round(x, 6), round(y, 6)] for x, y in patio["contorno"]] if patio else None,
    }
    with open(RUTA_FLOTA, "w", encoding="utf-8") as f:
        json.dump(flota, f, ensure_ascii=False)
    llegadas["actualizado"] = flota["actualizado"]
    temporal = RUTA_LLEGADAS_CYH + ".tmp"
    with open(temporal, "w", encoding="utf-8") as f:
        json.dump(llegadas, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(temporal, RUTA_LLEGADAS_CYH)
    print(f"Tablero de la flota: {len(maquinas)} maquinas, {descargas} dias descargados, "
          f"{len(sin_senal)} alertas de GPS sin senal, {len(flota['sin_geocerca_30_dias'])} maquinas/lugares sin geocerca.")
    return flota


def elegir_geocercas(geocercas, texto):
    """Geocercas pedidas en `texto` (separadas por coma): nombre exacto, campo
    (raiz del nombre: "Avoamerica" son todas las Avoamerica) o rango de numeros
    ("Candelaria 5-12"). Sin tildes ni mayusculas."""
    normalizar = lambda t: unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower().strip()
    elegidas = []
    for entrada in [e.strip() for e in texto.split(",") if e.strip()]:
        rango = re.match(r"^(.*?)\s+(\d+)\s*-\s*(\d+)$", entrada)
        for g in geocercas:
            nombre = normalizar(g["nombre"])
            if rango:
                base, desde, hasta = normalizar(rango.group(1)), int(rango.group(2)), int(rango.group(3))
                numero = re.match(r"^(.*?)\s+(\d+)$", nombre)
                elegida = bool(numero) and numero.group(1) == base and desde <= int(numero.group(2)) <= hasta
            else:
                elegida = nombre == normalizar(entrada) or raiz_campo(g["nombre"]) == normalizar(entrada)
            if elegida and g not in elegidas:
                elegidas.append(g)
    return elegidas


def limpiar_resultados_desde(seleccion, desde):
    """Borra los resultados calculados de esas geocercas desde la fecha `desde`
    (historial, pasadas de las hileras en la memoria y avance), para que el
    recalculo los reemplace y nada se cuente dos veces. Lo anterior se mantiene."""
    fecha = desde.strftime("%Y-%m-%d")
    corte = datetime(desde.year, desde.month, desde.day, tzinfo=ZONA_HORARIA).timestamp()
    nombres = {g["nombre"] for g in seleccion}
    historico = cargar_historico()
    quedan = [r for r in historico if not (r["cuartel"] in nombres and r["fecha"] >= fecha)]
    guardar_historico(quedan)
    estado_avance = cargar_estado_avance()
    for geo in seleccion:
        claves = sorted({c for u in UNIDADES for c in claves_de(u["id"], geo["nombre"])})
        for labor in claves:  # cada clave labor|temporada (y repaso)
            trabajos = []
            for u in UNIDADES:
                if labor not in claves_de(u["id"], geo["nombre"]):
                    continue
                referencia, hileras, _ = cargar_estado(u["id"], geo["nombre"], labor)
                if referencia is None:
                    continue
                hileras = [h for h in hileras if any(f < fecha for f in h.fechas)]
                for h in hileras:
                    h.fechas = {f for f in h.fechas if f < fecha}
                if hileras:
                    area = sum(r["area_trabajada_ha"] for r in quedan if r["cuartel"] == geo["nombre"]
                               and r["maquina"] == u["nombre"] and r["labor"] == labor_visible(labor)
                               and (r.get("temporada") or None) == temporada_de_clave(labor)
                               and (r.get("repaso") or 0) == repaso_de_clave(labor))
                    guardar_estado(u["id"], geo["nombre"], labor, referencia, hileras, area)
                    trabajos.append((referencia, hileras, u["nombre"]))
                else:
                    os.remove(ruta_memoria(u["id"], geo["nombre"], labor))
                    claves_de(u["id"], geo["nombre"]).remove(labor)
            clave = clave_avance(geo["nombre"], labor)
            if clave not in estado_avance:
                continue
            if labor == LABOR_CON_PASADAS:
                e = estado_avance[clave]
                e["pasadas"] = [p for p in e.get("pasadas", []) if p[1] < corte]
                for k in ("en_curso", "tramos_ultima", "sueltas", "despues_cierre"):
                    e[k] = [t for t in e.get(k, []) if t[0] < corte]
                e["incompletas"] = [x for x in e.get("incompletas", []) if x[1] < corte]
                if not e["pasadas"]:
                    e["tramos_ultima"] = []
                    e.pop("hora_cierre", None)
                elif (e.get("hora_cierre") or 0) >= corte:
                    e["hora_cierre"] = e["pasadas"][-1][1]
                e["fraccion_en_curso"] = fraccion_de_tramos(geo, e["en_curso"])
                if not (e["pasadas"] or e["en_curso"] or e["sueltas"]):
                    del estado_avance[clave]
            elif trabajos:
                estado_avance[clave]["max_fraccion"] = fraccion_trabajada(
                    geo, celdas_trabajadas(geo, trabajos, regla_de(labor)))
                if (estado_avance[clave].get("fecha_completo") or "") >= fecha:
                    estado_avance[clave].pop("fecha_completo", None)
            else:
                del estado_avance[clave]
    guardar_estado_avance(estado_avance)
    print(f"Limpieza desde el {fecha}: {len(historico) - len(quedan)} registros del historial, "
          f"memoria y avance de {len(seleccion)} geocercas.")


def resultado_desde_memoria(geocercas):
    """[(maquina, {(geocerca, clave): (referencia, hileras, area)}, [])] de la memoria."""
    resultado = []
    for unidad in UNIDADES:
        por_geocerca = {}
        for geo in geocercas:
            for clave in claves_de(unidad["id"], geo["nombre"]):
                referencia, hileras, area = cargar_estado(unidad["id"], geo["nombre"], clave)
                if referencia is not None and hileras:
                    por_geocerca[(geo["nombre"], clave)] = (referencia, hileras, area)
        resultado.append((unidad["nombre"], por_geocerca, []))
    return resultado


def es_corrida_de_la_noche():
    """Corrida diaria normal: sin fechas manuales, diagnostico, recalculo,
    recuperacion ni modo flota."""
    return MODO_NUBE and not any(os.environ.get(v, "").strip() for v in (
        "FECHA_INICIO_MANUAL", "FECHA_FIN_MANUAL", "MODO_DIAGNOSTICO", "LABORES_RECALCULO",
        "RECUPERAR_GEOCERCAS", "MODO_FLOTA"))


def main():
    if es_corrida_de_la_noche() and os.path.exists(RUTA_ULTIMA_CORRIDA):
        with open(RUTA_ULTIMA_CORRIDA, "r", encoding="utf-8") as f:
            ultima = json.load(f)
        if ultima.get("dia_procesado") == FECHA_FIN.strftime("%Y-%m-%d"):
            # Volver a procesar un dia lo dejaria en ~0 ha (el avance ya esta en su maximo).
            print(f"El dia {ultima['dia_procesado']} ya lo proceso la corrida de las {ultima.get('termino')}: no se repite.")
            return
    print("Conectando con Wialon...")
    sid = wialon_login(TOKEN)
    print("Conectado.")

    if MODO_DIAGNOSTICO:
        if os.environ.get("PRUEBA_INFO_UNIDAD", "").strip():
            info_unidad(sid, os.environ["PRUEBA_INFO_UNIDAD"].strip())
        if os.environ.get("PRUEBA_CASOS", "").strip():
            prueba_casos(sid)
            return
        if os.environ.get("PRUEBA_ESTADO", "").strip() or os.environ.get("PRUEBA_GEOCERCA_NUEVA", "").strip():
            prueba_estado_y_geocerca_nueva(sid)
            return
        unidad_prueba = os.environ.get("PRUEBA_PASADAS_UNIDAD", "").strip()
        if unidad_prueba:
            prueba_pasadas(sid, unidad_prueba)
            return
        configuradas = {u["id"]: u for u in UNIDADES}
        for id_wialon, nombre in obtener_unidades_wialon(sid):
            u = configuradas.get(id_wialon)
            print(f"DIAG unidad wialon | {nombre} | id {id_wialon} | "
                  f"{'labor: ' + u.get('labor', 'SIN LABOR') if u else 'NO ESTA EN config.json'}")
        return

    if os.environ.get("MODO_FLOTA", "").strip() in ("1", "true", "si"):
        # Corrida liviana (cada 4 horas): solo el tablero de la flota.
        geocercas = obtener_geocercas(sid)
        patio = next((g for g in obtener_geocercas(sid, filtrar=False)
                      if g["nombre"].strip().lower() == GEOCERCA_PATIO.strip().lower()), None)
        construir_flota(sid, geocercas, patio)
        alarmas_trabajo_sin_ha()
        return

    print("Descargando geocercas (cuarteles reales)...")
    geocercas = obtener_geocercas(sid)
    print(f"Se encontraron {len(geocercas)} geocercas de tipo poligono que califican como cuartel.")
    for geo in geocercas:
        print(f"  - {geo['nombre']}: {geo['area_ha']:.2f} ha, {len(geo['contorno'])} puntos de contorno")
    print("Geocercas superpuestas (regla del 95 %):")
    for linea in INFORME_SUPERPOSICIONES:
        print(f"  - {linea}")
    for a, b in CONFLICTOS_GEOCERCAS:
        print(f"  - se decide dia a dia segun el recorrido: {a} / {b}")
    if not geocercas:
        print("ADVERTENCIA: no hay geocercas creadas en Wialon todavia (o ninguna calza con "
              "'cuarteles_incluidos' en config.json). Revisa el nombre exacto.")

    patio = next((g for g in obtener_geocercas(sid, filtrar=False)
                  if g["nombre"].strip().lower() == GEOCERCA_PATIO.strip().lower()), None)

    # Geocercas nuevas (no estaban en la corrida anterior): se calculan solas
    # con los ultimos DIAS_GEOCERCA_NUEVA dias de todas las maquinas. La
    # primera vez se registran todas como conocidas, sin recalcular.
    conocidas = cargar_geocercas_conocidas()
    if RECUPERAR_GEOCERCAS:
        seleccion = elegir_geocercas(geocercas, RECUPERAR_GEOCERCAS)
        print(f"Recuperacion manual del {FECHA_INICIO.date()} al {FECHA_FIN.date()}, todas las labores, "
              f"{len(seleccion)} geocercas: {', '.join(g['nombre'] for g in seleccion)}")
        cargar_estilos()
        limpiar_resultados_desde(seleccion, FECHA_INICIO)
        estado_avance = cargar_estado_avance()
        df_resumen, df_detalle, _, diagnostico, extra = generar_reporte(
            sid, seleccion, estado_avance, FECHA_INICIO, FECHA_FIN, geocercas, None, detectar_fuera=False)
        resultado_por_unidad = resultado_desde_memoria(geocercas)
        if conocidas is not None:
            # Solo se registran las recuperadas; otras nuevas siguen esperando a la corrida diaria.
            conocidas.update({g["id_wialon"]: g["nombre"] for g in seleccion})
            with open(RUTA_GEOCERCAS_CONOCIDAS, "w", encoding="utf-8") as f:
                json.dump(conocidas, f, ensure_ascii=False, indent=1)
        guardar_estilos()
        print("Recuperacion manual: el panel de maquinas no se modifica.")
    nuevas = [] if conocidas is None or LABORES_RECALCULO or RECUPERAR_GEOCERCAS else [g for g in geocercas if g["id_wialon"] not in conocidas]
    if LABORES_RECALCULO:
        print(f"Recalculo solo de las labores: {', '.join(LABORES_RECALCULO)} ({len(UNIDADES_A_CALCULAR)} maquinas).")
    existentes = [g for g in geocercas if g not in nuevas]

    if not RECUPERAR_GEOCERCAS:
        print(f"Procesando del {FECHA_INICIO.date()} al {FECHA_FIN.date()}...")
        estado_avance = cargar_estado_avance()
        cargar_estilos()
        df_resumen, df_detalle, resultado_por_unidad, diagnostico, extra = generar_reporte(
            sid, existentes, estado_avance, FECHA_INICIO, FECHA_FIN, geocercas, patio,
            detectar_fuera=not LABORES_RECALCULO)
    if nuevas:
        desde_nuevas = FECHA_FIN - timedelta(days=DIAS_GEOCERCA_NUEVA - 1)
        print(f"Geocercas nuevas ({len(nuevas)}): {', '.join(g['nombre'] for g in nuevas)}. "
              f"Se calculan del {desde_nuevas.date()} al {FECHA_FIN.date()}.")
        df_n, det_n, res_n, diag_n, _ = generar_reporte(
            sid, nuevas, estado_avance, desde_nuevas, FECHA_FIN, geocercas, None, detectar_fuera=False)
        df_resumen = pd.concat([df_resumen, df_n], ignore_index=True)
        df_detalle = pd.concat([df_detalle, det_n], ignore_index=True)
        diagnostico.update(diag_n)
        for (_, hpg, desc), (_, hpg_n, desc_n) in zip(resultado_por_unidad, res_n):
            hpg.update(hpg_n)
            desc.extend(desc_n)
    if not LABORES_RECALCULO and not RECUPERAR_GEOCERCAS:
        # En el recalculo por labores no se registran: una geocerca nueva debe
        # recuperar sus 30 dias en todas las labores en la corrida diaria.
        guardar_geocercas_conocidas(geocercas)
    guardar_estilos()
    guardar_alarmas(ALARMAS, None if RECUPERAR_GEOCERCAS else FECHA_INICIO.strftime("%Y-%m-%d"))

    if LABORES_RECALCULO or RECUPERAR_GEOCERCAS:
        print("Recalculo parcial: el panel de maquinas no se modifica.")
    else:
        estado_maquinas = actualizar_estado_maquinas(extra, FECHA_INICIO, FECHA_FIN, geocercas, patio)
        print(f"\nEstado de maquinas al {estado_maquinas['fecha']}: {len(estado_maquinas['en_patio'])} en "
              f"{GEOCERCA_PATIO}, {len(estado_maquinas['sin_geocerca'])} maquinas/lugares trabajando sin geocerca "
              f"(ultimos {DIAS_ALERTAS} dias).")

    print("\nDiagnostico: puntos GPS (de cualquier maquina, sumados) encontrados dentro de cada geocerca:")
    for nombre, cantidad in diagnostico.items():
        print(f"  - {nombre}: {cantidad} puntos")
    print()

    if not df_resumen.empty:
        actualizar_historico(df_resumen)
        print(f"Historico actualizado en: {RUTA_HISTORICO}")

    nombre_salida = os.path.join(
        CARPETA_REPORTES,
        f"hectareas_{FECHA_INICIO.date()}_a_{FECHA_FIN.date()}.xlsx",
    )
    with pd.ExcelWriter(nombre_salida) as writer:
        df_resumen.to_excel(writer, sheet_name="Resumen por cuartel", index=False)
        df_detalle.to_excel(writer, sheet_name="Detalle por hilera", index=False)

    print(f"Listo. Reporte generado en: {nombre_salida}")
    if df_resumen.empty:
        print("No se encontro actividad de trabajo en el periodo indicado.")
    else:
        print(df_resumen.to_string(index=False))

    ruta_kml = os.path.join(CARPETA_DATOS, "hileras_detectadas.kml")
    avance_total = avance_total_por_geocerca(resultado_por_unidad, geocercas, estado_avance)
    guardar_estado_avance(estado_avance)
    print("\nAvance por cuartel y labor (dentro de cada labor, lo repetido cuenta una vez):")
    for nombre_geo, entrada in sorted(avance_total.items()):
        for labor, info in sorted(entrada["labores"].items()):
            if labor == LABOR_CON_PASADAS:
                detalle = f"{info['pasadas_completas']} pasadas completas, en curso {info['porcentaje_en_curso']:.1f}%"
                if "repaso" in info:
                    r = info["repaso"]
                    previos = f"{r['repasos_completos']} repasos completos + " if r["repasos_completos"] else ""
                    print(f"  - {nombre_geo} – {labor} – repaso: {previos}{r['porcentaje']:.1f}%")
            else:
                detalle = (f"{info['trabajado_ha']:.2f} de {entrada['area_total_ha']:.2f} ha "
                           f"({info['porcentaje']:.1f}%){' -> COMPLETO' if info['completo'] else ''}")
            print(f"  - {nombre_geo} – {labor}: {detalle}")
    with open(RUTA_AVANCE_CUARTELES, "w", encoding="utf-8") as f:
        json.dump({"umbral_cierre": UMBRAL_CIERRE_PORCENTAJE, "cuarteles": avance_total},
                  f, ensure_ascii=False, indent=2)
    guardar_geocercas_web(geocercas)

    # GitHub no acepta archivos de mas de 100 MB: si hay demasiadas hileras,
    # el mapa general lleva solo los contornos (cada maquina tiene el suyo).
    total_hileras = sum(len(h) for _, hpg, _ in resultado_por_unidad for _, h, _ in hpg.values())
    if total_hileras > MAXIMO_HILERAS_KML_GENERAL:
        print(f"Mapa general con solo contornos ({total_hileras} hileras, maximo {MAXIMO_HILERAS_KML_GENERAL}).")
        exportar_kml(ruta_kml, [], geocercas, avance_total)
    else:
        exportar_kml(ruta_kml, resultado_por_unidad, geocercas, avance_total)
    print(f"Mapa de revision generado en: {ruta_kml}")

    # Los KML por maquina ya no se guardan: la web los arma desde la geometria.
    print("Abrelo con Google Earth o subelo a Google My Maps para comparar contra la foto satelital.")

    carpeta_geometria = os.path.join(CARPETA_DATOS, "geometria")
    os.makedirs(carpeta_geometria, exist_ok=True)
    geocercas_por_nombre = {g["nombre"]: g for g in geocercas}
    for nombre_unidad, hileras_por_geocerca, _ in resultado_por_unidad:
        if not hileras_por_geocerca:
            continue
        cuarteles_json = {}
        for k_clave, ((nombre_geo, clave), (referencia, hileras, area_acumulada_ha)) in enumerate(
                sorted(hileras_por_geocerca.items(), key=lambda x: (x[0][0], x[0][1]))):
            if referencia is None:
                continue
            geo = geocercas_por_nombre.get(nombre_geo)
            labor = labor_visible(clave)
            completo = labor_completa(avance_total, nombre_geo, labor)
            _, cruzadas = filtrar_hileras_regulares(hileras)
            ids_cruzadas = {h.id for h in cruzadas}

            contorno_m = [punto_a_metros(p, referencia) for p in geo["contorno"]] if geo else []
            filas = []
            for h in hileras:
                p1_m = (h.origen[0] + h.direccion[0] * h.min_proy, h.origen[1] + h.direccion[1] * h.min_proy)
                p2_m = (h.origen[0] + h.direccion[0] * h.max_proy, h.origen[1] + h.direccion[1] * h.max_proy)
                if math.hypot(p2_m[0] - p1_m[0], p2_m[1] - p1_m[1]) < 1.0:
                    continue
                lon1, lat1 = metros_a_punto(p1_m, referencia)
                lon2, lat2 = metros_a_punto(p2_m, referencia)
                if not all(math.isfinite(v) for v in (lon1, lat1, lon2, lat2)):
                    continue
                fila = {
                    # Varias temporadas en el mismo cuartel: ids distintos.
                    "id": h.id + 100000 * k_clave, "p1": [lon1, lat1], "p2": [lon2, lat2],
                    "fechas": sorted(h.fechas),
                    "completa": bool(contorno_m) and bool(hilera_llega_a_los_bordes(h, contorno_m)),
                    "cuenta": bool(h.id not in ids_cruzadas),
                }
                # Para filtrar por fechas: dia en que quedo completa y, si se
                # trabajo en varios dias, el tramo recorrido cada dia.
                if fila["completa"]:
                    fila["completa_desde"] = completa_desde(h, contorno_m)
                tramos = tramos_por_fecha(h) if len(h.fechas) > 1 else None
                if tramos:
                    fila["tramos"] = []
                    for fecha, (ini, fin) in sorted(tramos.items()):
                        a = metros_a_punto((h.origen[0] + h.direccion[0] * ini, h.origen[1] + h.direccion[1] * ini), referencia)
                        b = metros_a_punto((h.origen[0] + h.direccion[0] * fin, h.origen[1] + h.direccion[1] * fin), referencia)
                        fila["tramos"].append([fecha, [round(a[0], 7), round(a[1], 7)], [round(b[0], 7), round(b[1], 7)]])
                elif len(h.fechas) > 1:
                    fila["tramos_aprox"] = True
                filas.append(fila)
            if filas:
                previo = cuarteles_json.get(nombre_geo)
                cuarteles_json[nombre_geo] = {
                    "labor": labor,
                    "completo": bool(completo),
                    "contorno": geo["contorno"] if geo else [],
                    "hileras": (previo["hileras"] if previo else []) + filas,
                }
        if cuarteles_json:
            ruta_geo = os.path.join(carpeta_geometria, f"{slug(nombre_unidad)}.json")
            with open(ruta_geo, "w", encoding="utf-8") as f:
                json.dump(cuarteles_json, f, ensure_ascii=False)
    print(f"Geometria para filtrar por fecha generada en: {carpeta_geometria}")

    if not LABORES_RECALCULO:
        # La sesion de Wialon vence tras 5 min sin uso, y armar avance, mapas y
        # geometria puede tardar mas: se vuelve a conectar antes del tablero.
        construir_flota(wialon_login(TOKEN), geocercas, patio)
        alarmas_trabajo_sin_ha()
    if es_corrida_de_la_noche():
        with open(RUTA_ULTIMA_CORRIDA, "w", encoding="utf-8") as f:
            json.dump({"dia_procesado": FECHA_FIN.strftime("%Y-%m-%d"),
                       "termino": datetime.now(ZONA_HORARIA).strftime("%Y-%m-%d %H:%M")}, f)


if __name__ == "__main__":
    main()
