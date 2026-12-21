// Worker de Cloudflare "wialon-walter": conector MCP de Wialon SOLO LECTURA
// (pedido del usuario 21-dic-2026) para que Walter (la tarea diaria del canal
// "Agente Wialon") y Claude consulten Wialon a cualquier hora, sin el Mac.
//
// Es un Worker aparte: NO toca "disparador-reporte" ni nada de lo que ya corre.
// Se pega entero en el editor de Cloudflare (Edit code -> Cmd+A -> Cmd+V -> Deploy).
//
// Secretos del Worker (los carga el usuario en Cloudflare: Settings -> Variables
// and Secrets; nunca en este archivo, el repositorio ni el chat):
//   WIALON_TOKEN    token de Wialon de solo lectura.
//   CLAVE_CONECTOR  clave propia, de 24 caracteres o mas. Sin ella en la
//                   direccion, el Worker no responde nada.
// Variable opcional (texto normal, no secreta):
//   WIALON_HOST     servidor de la API (por defecto https://hst-api.wialon.com).
//
// Direcciones:
//   /mcp/<CLAVE_CONECTOR>     la que se pega en Claude (Settings -> Plugins ->
//                             Add custom connector).
//   /prueba/<CLAVE_CONECTOR>  se abre en el navegador: entra a Wialon, cuenta
//                             las maquinas y sale. Sirve para ver que todo anda.
//   Cualquier otra direccion responde "No encontrado".
//
// SOLO LECTURA: la funcion wialon() rechaza cualquier comando de Wialon que no
// este en COMANDOS_PERMITIDOS (todos son de consulta). Ademas conviene que el
// token sea de solo lectura (permisos 0x100 + 0x200 = 768), asi Wialon mismo
// rechaza cualquier cambio.

const VERSION = '1.0 (21-12-2026)';
const ZONA = 'America/Santiago';
const GEOCERCAS_URL = 'https://raw.githubusercontent.com/jpfernandez428/reporte-hectareas/main/docs/datos/geocercas.json';

// Mismas reglas que wialon_drive.py (contador propio, 17-12-2026).
const INTERVALO_MAXIMO_S = 900;          // mas de 15 min sin mensajes no se cuenta
const VELOCIDAD_MOVIMIENTO_KMH = 1;
const PARAMETRO_LLAVE_DEFECTO = 'io_239';
const PARAMETROS_VOLTAJE = ['pwr_ext', 'io_66'];
const UMBRAL_MOTOR_12V = 13.2, UMBRAL_MOTOR_24V = 26.4;
const VELOCIDAD_TRASLADO_KMH = 20;
const MAX_DIAS_HORAS = 14, MAX_DIAS_INFORME = 31;

const COMANDOS_PERMITIDOS = new Set([
  'token/login', 'core/logout', 'core/search_items', 'core/search_item',
  'messages/load_interval',
  'report/exec_report', 'report/get_result_rows', 'report/select_result_rows',
  'report/cleanup_result',
]);

// ---------------------------------------------------------------------------
// Wialon
// ---------------------------------------------------------------------------
const ERRORES_WIALON = {
  1: 'sesion invalida', 4: 'datos de consulta invalidos', 5: 'error del servidor de Wialon',
  6: 'error desconocido de Wialon', 7: 'acceso denegado (el token no tiene permiso para esto)',
  8: 'token invalido o vencido', 1003: 'Wialon esta ocupado, intenta de nuevo en un rato',
};

function hostWialon(env) {
  return String(env.WIALON_HOST || 'https://hst-api.wialon.com').replace(/\/+$/, '');
}

async function wialon(env, svc, params, sid) {
  if (!COMANDOS_PERMITIDOS.has(svc)) throw new Error(`comando ${svc} no permitido (este conector es solo de lectura)`);
  const cuerpo = new URLSearchParams({ svc, params: JSON.stringify(params) });
  if (sid) cuerpo.set('sid', sid);
  const r = await fetch(`${hostWialon(env)}/wialon/ajax.html`, { method: 'POST', body: cuerpo });
  let d;
  try { d = await r.json(); } catch (e) { throw new Error(`Wialon no respondio bien (${svc}, HTTP ${r.status})`); }
  if (d && !Array.isArray(d) && d.error) {
    throw new Error(`Wialon respondio error ${d.error}: ${ERRORES_WIALON[d.error] || 'sin detalle'} (${svc})`);
  }
  return d;
}

// Abre una sesion, ejecuta fn(sesion) y siempre la cierra.
async function conSesion(env, fn) {
  if (!env.WIALON_TOKEN) throw new Error('falta el secreto WIALON_TOKEN en Cloudflare');
  const login = await wialon(env, 'token/login', { token: String(env.WIALON_TOKEN).trim() });
  const s = { sid: login.eid, uid: login.user && login.user.id };
  if (!s.sid) throw new Error('Wialon no entrego sesion');
  try { return await fn(s); }
  finally { await wialon(env, 'core/logout', {}, s.sid).catch(() => {}); }
}

const FLAGS_UNIDAD = 0x1 | 0x400 | 0x1000 | 0x2000 | 0x200000; // base, ultimo mensaje, sensores, contadores, conexion

async function unidades(env, s) {
  const d = await wialon(env, 'core/search_items', {
    spec: { itemsType: 'avl_unit', propName: 'sys_name', propValueMask: '*', sortType: 'sys_name' },
    force: 1, flags: FLAGS_UNIDAD, from: 0, to: 0,
  }, s.sid);
  return d.items || [];
}

function normalizar(t) {
  return String(t || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/\s+/g, ' ').trim();
}

// Busca una maquina por nombre (exacto, o que contenga el texto) o por id.
async function buscarUnidad(env, s, maquina) {
  const lista = await unidades(env, s);
  const q = normalizar(maquina);
  if (!q) throw new Error('falta el nombre de la maquina');
  const porId = lista.find(u => String(u.id) === String(maquina).trim());
  if (porId) return porId;
  const exacta = lista.filter(u => normalizar(u.nm) === q);
  if (exacta.length === 1) return exacta[0];
  // "Tractor 10" no debe calzar con "Tractor 100": se compara palabra por palabra.
  const palabras = q.split(' ');
  const parecidas = lista.filter(u => {
    const n = ' ' + normalizar(u.nm) + ' ';
    return palabras.every(p => n.includes(' ' + p + ' ')) || n.includes(' ' + q + ' ');
  });
  if (parecidas.length === 1) return parecidas[0];
  const sueltas = parecidas.length ? parecidas : lista.filter(u => normalizar(u.nm).includes(q));
  if (sueltas.length === 1) return sueltas[0];
  if (!sueltas.length) throw new Error(`no hay ninguna maquina que se llame "${maquina}". Usa lista_maquinas para ver los nombres.`);
  throw new Error(`"${maquina}" calza con varias maquinas: ${sueltas.slice(0, 15).map(u => u.nm).join(' | ')}. Escribe el nombre completo.`);
}

// ---------------------------------------------------------------------------
// Hora de Chile
// ---------------------------------------------------------------------------
function desfaseChileMin(ms) {
  const parte = new Intl.DateTimeFormat('en-US', { timeZone: ZONA, timeZoneName: 'longOffset' })
    .formatToParts(new Date(ms)).find(p => p.type === 'timeZoneName');
  const m = /GMT([+-])(\d{2}):?(\d{2})?/.exec(parte ? parte.value : '');
  if (!m) return 0;
  return (m[1] === '-' ? -1 : 1) * (Number(m[2]) * 60 + Number(m[3] || 0));
}

function leerFecha(texto, nombre) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(texto || '').trim());
  if (!m) throw new Error(`${nombre} debe venir como AAAA-MM-DD (por ejemplo 2026-12-20)`);
  return [Number(m[1]), Number(m[2]), Number(m[3])];
}

// Segundo Unix de las 00:00 de Chile de esa fecha.
function inicioDiaChile(fecha) {
  const [y, mo, d] = leerFecha(fecha, 'la fecha');
  const utc = Date.UTC(y, mo - 1, d);
  let t = utc - desfaseChileMin(utc) * 60000;
  t = utc - desfaseChileMin(t) * 60000;
  // El dia del cambio a horario de verano las 00:00 no existen: parte a la 01:00.
  if (horaChile(t / 1000).slice(0, 10) !== fecha) t += 3600 * 1000;
  return Math.floor(t / 1000);
}

function sumarDias(fecha, n) {
  const [y, mo, d] = leerFecha(fecha, 'la fecha');
  return new Date(Date.UTC(y, mo - 1, d + n)).toISOString().slice(0, 10);
}

function hoyChile() {
  return new Intl.DateTimeFormat('en-CA', { timeZone: ZONA, year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
}

function horaChile(t, conFecha = true) {
  if (!t) return null;
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-CA', {
    timeZone: ZONA, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(new Date(t * 1000)).map(x => [x.type, x.value]));
  return conFecha ? `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}` : `${p.hour}:${p.minute}`;
}

function rangoFechas(desde, hasta, maximo) {
  const ini = desde || hoyChile();
  const fin = hasta || ini;
  leerFecha(ini, 'desde'); leerFecha(fin, 'hasta');
  if (fin < ini) throw new Error('"hasta" no puede ser antes que "desde"');
  const dias = [];
  for (let f = ini; f <= fin; f = sumarDias(f, 1)) {
    dias.push(f);
    if (dias.length > maximo) throw new Error(`son demasiados dias: maximo ${maximo} por consulta`);
  }
  return dias;
}

// ---------------------------------------------------------------------------
// Lectura de mensajes (mismas reglas que wialon_drive.py)
// ---------------------------------------------------------------------------
function valorParametro(m, p) {
  const e = /^in(\d+)$/.exec(p || '');
  if (e) return ((m.i || 0) >> (Number(e[1]) - 1)) & 1;
  if (!/^[A-Za-z_]\w*$/.test(p || '')) return null;
  const v = (m.p || {})[p];
  return v === undefined ? null : v;
}

function parametroLlave(u) {
  for (const s of Object.values(u.sens || {})) {
    if ((s.t === 'engine operation' || s.t === 'ignition') && /^[A-Za-z_]\w*$/.test(s.p || '')) return s.p;
  }
  return PARAMETRO_LLAVE_DEFECTO;
}

function parametroVoltaje(mensajes) {
  return PARAMETROS_VOLTAJE.find(p => mensajes.some(m => m && m.p && p in m.p)) || null;
}

function voltaje(m, p) {
  const v = p ? Number(valorParametro(m, p)) : NaN;
  if (valorParametro(m, p) === null || !Number.isFinite(v)) return null;
  return Math.round((v > 100 ? v / 1000 : v) * 100) / 100;   // io_66 viene en milivolts
}

function llave(m, p) {
  const v = valorParametro(m, p);
  if (v === null) return null;
  const n = Number(v);
  return Number.isFinite(n) ? (n > 0 ? 1 : 0) : null;
}

const velocidad = m => Number((m.pos || {}).s || 0);

function posicion(m) {
  const p = m.pos || {};
  if (p.x == null || p.y == null || (p.x === 0 && p.y === 0)) return null;
  return [Number(p.x), Number(p.y)];
}

function umbralMotor(mensajes, pv) {
  const v = mensajes.map(m => voltaje(m, pv)).filter(x => x !== null && x > 5);
  if (!v.length) return null;
  return Math.min(...v) > 20 ? UMBRAL_MOTOR_24V : UMBRAL_MOTOR_12V;
}

function motor(m, pl, pv, umbral) {
  const k = llave(m, pl);
  if (k === null) return null;
  if (!k) return 0;
  const v = voltaje(m, pv);
  if (umbral === null || v === null) return null;
  return v >= umbral ? 1 : 0;
}

function distanciaKm(a, b) {
  const r = Math.PI / 180, R = 6371;
  const dLat = (b[1] - a[1]) * r, dLon = (b[0] - a[0]) * r;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[1] * r) * Math.cos(b[1] * r) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

async function mensajesIntervalo(env, s, idUnidad, desde, hasta) {
  const d = await wialon(env, 'messages/load_interval', {
    itemId: idUnidad, timeFrom: desde, timeTo: hasta, flags: 0, flagsMask: 0, loadCount: 0xFFFFFFFF,
  }, s.sid);
  return (d.messages || []).filter(m => m && m.t).sort((a, b) => a.t - b.t);
}

async function mensajesDia(env, s, idUnidad, fecha) {
  const ini = inicioDiaChile(fecha);
  return mensajesIntervalo(env, s, idUnidad, ini, inicioDiaChile(sumarDias(fecha, 1)) - 1);
}

const redondear = (x, n = 1) => Math.round(x * 10 ** n) / 10 ** n;

function resumir(mensajes, pl, pv, geocercas) {
  const seg = { llave: 0, motor: 0, llave_motor_apagado: 0, llave_sin_voltaje: 0, movimiento: 0, llave_sin_movimiento: 0, movimiento_sin_llave: 0 };
  const umbral = umbralMotor(mensajes, pv);
  const tramos = [];
  let tramo = null, km = 0, ultimoPunto = null;
  const porGeocerca = {};
  for (let i = 0; i < mensajes.length; i++) {
    const a = mensajes[i], b = mensajes[i + 1];
    const pa = posicion(a);
    if (pa && ultimoPunto) {
      const dk = distanciaKm(ultimoPunto, pa);
      if (dk < 5) km += dk;               // saltos de mas de 5 km entre dos mensajes = error de GPS
    }
    if (pa) ultimoPunto = pa;
    if (!b) break;
    const dt = b.t - a.t;
    if (!(dt > 0 && dt <= INTERVALO_MAXIMO_S)) { if (tramo) { tramos.push(tramo); tramo = null; } continue; }
    const k = llave(a, pl), mov = velocidad(a) >= VELOCIDAD_MOVIMIENTO_KMH, mo = motor(a, pl, pv, umbral);
    if (k) {
      seg.llave += dt;
      if (mo === 1) seg.motor += dt; else if (mo === 0) seg.llave_motor_apagado += dt; else seg.llave_sin_voltaje += dt;
      if (!mov) seg.llave_sin_movimiento += dt;
      if (tramo) tramo.fin = b.t; else tramo = { ini: a.t, fin: b.t };
    } else if (tramo) { tramos.push(tramo); tramo = null; }
    if (mov) { seg.movimiento += dt; if (k === 0) seg.movimiento_sin_llave += dt; }
    if (mo === 1 && geocercas && pa) {
      const g = geocercaDe(pa[0], pa[1], geocercas) || 'fuera de geocerca';
      porGeocerca[g] = (porGeocerca[g] || 0) + dt;
    }
  }
  if (tramo) tramos.push(tramo);
  const est = l => l.length ? { min: Math.min(...l), max: Math.max(...l), prom: redondear(l.reduce((x, y) => x + y, 0) / l.length, 2) } : null;
  const conLlave = mensajes.filter(m => llave(m, pl)).map(m => voltaje(m, pv)).filter(v => v !== null);
  const sinLlave = mensajes.filter(m => llave(m, pl) === 0).map(m => voltaje(m, pv)).filter(v => v !== null);
  const minutos = Object.fromEntries(Object.entries(seg).map(([k, v]) => [k, redondear(v / 60)]));
  return {
    minutos,
    horas_motor_propias: redondear(seg.motor / 3600, 2),
    horas_llave: redondear(seg.llave / 3600, 2),
    umbral_voltaje_motor: umbral,
    tramos_con_llave: tramos.filter(t => t.fin - t.ini >= 60)
      .map(t => ({ desde: horaChile(t.ini, false), hasta: horaChile(t.fin, false), minutos: redondear((t.fin - t.ini) / 60) })),
    km_recorridos_aprox: redondear(km, 1),
    velocidad_max_kmh: redondear(Math.max(0, ...mensajes.map(velocidad)), 1),
    voltaje_con_llave: est(conLlave),
    voltaje_sin_llave: est(sinLlave),
    minutos_motor_por_geocerca: geocercas ? Object.entries(porGeocerca).sort((x, y) => y[1] - x[1]).slice(0, 15)
      .map(([g, v]) => ({ geocerca: g, minutos: redondear(v / 60) })) : undefined,
  };
}

function seriePorMinuto(mensajes, pl, pv, geocercas) {
  const umbral = umbralMotor(mensajes, pv);
  const grupos = new Map();
  for (const m of mensajes) {
    const h = horaChile(m.t, false);
    if (!grupos.has(h)) grupos.set(h, []);
    grupos.get(h).push(m);
  }
  const filas = [];
  for (const [h, g] of grupos) {
    const ll = g.map(m => llave(m, pl)).filter(x => x !== null);
    const mo = g.map(m => motor(m, pl, pv, umbral)).filter(x => x !== null);
    const vo = g.map(m => voltaje(m, pv)).filter(x => x !== null);
    const pts = g.map(posicion).filter(Boolean);
    const p = pts[pts.length - 1];
    filas.push([h, ll.length ? Math.max(...ll) : null, mo.length ? Math.max(...mo) : null,
      redondear(Math.max(...g.map(velocidad)), 1), vo.length ? redondear(vo.reduce((a, b) => a + b, 0) / vo.length, 2) : null,
      p ? redondear(p[1], 6) : null, p ? redondear(p[0], 6) : null,
      p && geocercas ? (geocercaDe(p[0], p[1], geocercas) || '') : null, g.length]);
  }
  return { columnas: ['hora', 'llave', 'motor', 'velocidad_kmh', 'voltaje', 'latitud', 'longitud', 'geocerca', 'mensajes'], filas };
}

// ---------------------------------------------------------------------------
// Geocercas (los mismos contornos que publica la corrida de la noche)
// ---------------------------------------------------------------------------
let GEOCERCAS = null, GEOCERCAS_HORA = 0;

async function cargarGeocercas() {
  if (GEOCERCAS && Date.now() - GEOCERCAS_HORA < 6 * 3600 * 1000) return GEOCERCAS;
  try {
    const r = await fetch(GEOCERCAS_URL, { cf: { cacheTtl: 3600 } });
    const datos = await r.json();
    const lista = [];
    for (const [nombre, g] of Object.entries(datos || {})) {
      const c = (g && g.contorno) || [];
      if (c.length < 3) continue;
      const xs = c.map(p => p[0]), ys = c.map(p => p[1]);
      lista.push({ nombre, area: g.area_ha || 0, c, caja: [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)] });
    }
    lista.sort((a, b) => a.area - b.area);   // la mas chica primero (cuartel dentro de un campo)
    GEOCERCAS = lista; GEOCERCAS_HORA = Date.now();
  } catch (e) {
    GEOCERCAS = GEOCERCAS || [];
  }
  return GEOCERCAS;
}

function dentro(lon, lat, c) {
  let adentro = false;
  for (let i = 0, j = c.length - 1; i < c.length; j = i++) {
    const [xi, yi] = c[i], [xj, yj] = c[j];
    if ((yi > lat) !== (yj > lat) && lon < (xj - xi) * (lat - yi) / (yj - yi) + xi) adentro = !adentro;
  }
  return adentro;
}

const CACHE_PUNTOS = new Map();
function geocercaDe(lon, lat, geocercas) {
  const clave = `${lon.toFixed(4)},${lat.toFixed(4)}`;
  if (CACHE_PUNTOS.has(clave)) return CACHE_PUNTOS.get(clave);
  let r = '';
  for (const g of geocercas) {
    const [x0, x1, y0, y1] = g.caja;
    if (lon >= x0 && lon <= x1 && lat >= y0 && lat <= y1 && dentro(lon, lat, g.c)) { r = g.nombre; break; }
  }
  if (CACHE_PUNTOS.size > 20000) CACHE_PUNTOS.clear();
  CACHE_PUNTOS.set(clave, r);
  return r;
}

async function direccion(env, s, lon, lat) {
  if (!s.uid) return null;
  try {
    const host = new URL(hostWialon(env)).host;
    const r = await fetch(`https://geocode-maps.wialon.com/${host}/gis_geocode`, { method: 'POST', body: new URLSearchParams({
      coords: JSON.stringify([{ lon, lat }]), flags: '1255211008', uid: String(s.uid) }) });
    const d = await r.json();
    return Array.isArray(d) && d[0] ? String(d[0]).slice(0, 200) : null;
  } catch (e) { return null; }
}

// ---------------------------------------------------------------------------
// Herramientas
// ---------------------------------------------------------------------------
function fichaCorta(u) {
  const lm = u.lmsg || {};
  const pos = u.pos || {};
  const pl = parametroLlave(u);
  const pv = PARAMETROS_VOLTAJE.find(p => lm.p && p in lm.p) || null;
  const t = pos.t || lm.t || null;
  return {
    maquina: u.nm,
    id: u.id,
    ultimo_dato: horaChile(t),
    minutos_sin_datos: t ? Math.round((Date.now() / 1000 - t) / 60) : null,
    conectado_ahora: u.netconn === undefined ? null : !!u.netconn,
    latitud: pos.y != null ? redondear(pos.y, 6) : null,
    longitud: pos.x != null ? redondear(pos.x, 6) : null,
    velocidad_kmh: pos.s != null ? pos.s : null,
    llave: llave(lm, pl),
    voltaje: voltaje(lm, pv),
    horometro_wialon_h: u.cneh != null ? redondear(Number(u.cneh), 1) : null,
  };
}

const HERRAMIENTAS = [
  {
    name: 'lista_maquinas',
    description: 'Lista todas las maquinas (unidades) de Wialon de CYH con su ultimo dato: hora (Chile), minutos sin datos, posicion, velocidad, llave (1 dada / 0 cortada), voltaje y horometro de Wialon. Sirve para ver cual esta trabajando ahora, cual no manda senal y los nombres exactos.',
    inputSchema: { type: 'object', properties: {
      filtro: { type: 'string', description: 'Texto opcional para filtrar por nombre, por ejemplo "Tractor" o "Barredora".' },
    } },
  },
  {
    name: 'estado_maquina',
    description: 'Estado actual de una maquina: ultima posicion con hora (Chile), geocerca (cuartel/campo) y direccion, llave, voltaje, velocidad, si va en traslado (20 km/h o mas en los ultimos 30 min), horometro de Wialon, sensores y todos los parametros del ultimo mensaje.',
    inputSchema: { type: 'object', required: ['maquina'], properties: {
      maquina: { type: 'string', description: 'Nombre de la maquina como sale en Wialon (por ejemplo "Tractor 10") o su id.' },
    } },
  },
  {
    name: 'mensajes_dia',
    description: 'Mensajes del GPS de una maquina en un dia (hora de Chile). detalle "resumen" (por defecto): minutos con llave, horas de motor propias (llave + voltaje de carga), movimiento, tramos con llave, km, voltajes y minutos de motor por geocerca. "minuto": una fila por minuto con llave, motor, velocidad, voltaje, posicion y geocerca. "mensajes": cada mensaje con sus parametros (maximo 400; usa desde_hora/hasta_hora para acotar).',
    inputSchema: { type: 'object', required: ['maquina'], properties: {
      maquina: { type: 'string' },
      fecha: { type: 'string', description: 'AAAA-MM-DD. Por defecto hoy.' },
      detalle: { type: 'string', enum: ['resumen', 'minuto', 'mensajes'] },
      desde_hora: { type: 'string', description: 'HH:MM opcional, solo para detalle minuto o mensajes.' },
      hasta_hora: { type: 'string', description: 'HH:MM opcional, solo para detalle minuto o mensajes.' },
    } },
  },
  {
    name: 'horas_motor',
    description: `Horas por dia de una maquina en un rango de fechas (maximo ${MAX_DIAS_HORAS} dias): horas con llave (lo que cuenta Wialon), horas de motor propias (llave + voltaje de carga), minutos en movimiento, primer y ultimo mensaje, y el horometro de Wialon actual. Para todas las maquinas de un dia es mejor el archivo diario de Drive.`,
    inputSchema: { type: 'object', required: ['maquina', 'desde'], properties: {
      maquina: { type: 'string' },
      desde: { type: 'string', description: 'AAAA-MM-DD' },
      hasta: { type: 'string', description: 'AAAA-MM-DD. Por defecto igual a desde.' },
    } },
  },
  {
    name: 'lista_informes',
    description: 'Lista los informes (plantillas de reporte) guardados en Wialon, por ejemplo "Hora de Motor", con su recurso e id.',
    inputSchema: { type: 'object', properties: {} },
  },
  {
    name: 'correr_informe',
    description: `Corre un informe existente de Wialon (por ejemplo "Hora de Motor") para una maquina y un rango de fechas en hora de Chile (maximo ${MAX_DIAS_INFORME} dias) y devuelve sus tablas y totales. Solo lee: el resultado se borra al terminar.`,
    inputSchema: { type: 'object', required: ['informe', 'maquina', 'desde'], properties: {
      informe: { type: 'string', description: 'Nombre del informe (o parte del nombre), como sale en lista_informes.' },
      maquina: { type: 'string' },
      desde: { type: 'string', description: 'AAAA-MM-DD' },
      hasta: { type: 'string', description: 'AAAA-MM-DD. Por defecto igual a desde.' },
      max_filas: { type: 'number', description: 'Filas por tabla (por defecto 200, maximo 1000).' },
    } },
  },
].map(h => ({ ...h, annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: true } }));

function filtrarHoras(mensajes, desde, hasta) {
  if (!desde && !hasta) return mensajes;
  const ok = h => !h || /^\d{2}:\d{2}$/.test(h);
  if (!ok(desde) || !ok(hasta)) throw new Error('desde_hora y hasta_hora van como HH:MM');
  return mensajes.filter(m => { const h = horaChile(m.t, false); return (!desde || h >= desde) && (!hasta || h <= hasta); });
}

const ACCIONES = {
  async lista_maquinas(env, a) {
    return conSesion(env, async s => {
      const q = normalizar(a.filtro);
      const lista = (await unidades(env, s)).filter(u => !q || normalizar(u.nm).includes(q)).map(fichaCorta);
      return { consultado: horaChile(Date.now() / 1000), total: lista.length, maquinas: lista };
    });
  },

  async estado_maquina(env, a) {
    return conSesion(env, async s => {
      const u = await buscarUnidad(env, s, a.maquina);
      const f = fichaCorta(u);
      const lm = u.lmsg || {};
      const ahora = Math.floor(Date.now() / 1000);
      const t = (u.pos && u.pos.t) || lm.t;
      let ultimos = [];
      if (t) ultimos = await mensajesIntervalo(env, s, u.id, t - 30 * 60, t).catch(() => []);
      const vmax = Math.max(0, ...ultimos.map(velocidad));
      const geocercas = await cargarGeocercas();
      const geocerca = f.longitud != null ? (geocercaDe(f.longitud, f.latitud, geocercas) || 'fuera de geocerca') : null;
      const dir = f.longitud != null ? await direccion(env, s, f.longitud, f.latitud) : null;
      return {
        ...f,
        consultado: horaChile(ahora),
        geocerca,
        direccion: dir,
        velocidad_max_ultimos_30_min: redondear(vmax, 1),
        en_traslado: vmax >= VELOCIDAD_TRASLADO_KMH,
        mensajes_ultimos_30_min: ultimos.length,
        parametro_llave: parametroLlave(u),
        sensores: Object.values(u.sens || {}).map(x => ({ nombre: x.n, tipo: x.t, parametro: x.p })),
        contadores: { horometro_h: u.cneh ?? null, kilometraje_km: u.cnm ?? null },
        parametros_ultimo_mensaje: lm.p || {},
      };
    });
  },

  async mensajes_dia(env, a) {
    const fecha = a.fecha || hoyChile();
    leerFecha(fecha, 'la fecha');
    const detalle = a.detalle || 'resumen';
    return conSesion(env, async s => {
      const u = await buscarUnidad(env, s, a.maquina);
      const msgs = await mensajesDia(env, s, u.id, fecha);
      const pl = parametroLlave(u), pv = parametroVoltaje(msgs);
      const base = { maquina: u.nm, id: u.id, fecha, mensajes: msgs.length,
        primer_mensaje: horaChile(msgs[0] && msgs[0].t, false), ultimo_mensaje: horaChile(msgs.length ? msgs[msgs.length - 1].t : null, false),
        parametro_llave: pl, parametro_voltaje: pv };
      if (!msgs.length) return { ...base, nota: 'sin mensajes ese dia' };
      if (detalle === 'resumen') return { ...base, ...resumir(msgs, pl, pv, await cargarGeocercas()) };
      const parte = filtrarHoras(msgs, a.desde_hora, a.hasta_hora);
      if (detalle === 'minuto') return { ...base, ...seriePorMinuto(parte, pl, pv, await cargarGeocercas()) };
      if (detalle === 'mensajes') {
        const max = 400;
        return { ...base, mostrados: Math.min(max, parte.length), de: parte.length,
          nota: parte.length > max ? `se muestran los primeros ${max}; acota con desde_hora y hasta_hora` : undefined,
          lista: parte.slice(0, max).map(m => ({ hora: horaChile(m.t, false).concat(':' + String(new Date(m.t * 1000).getUTCSeconds()).padStart(2, '0')),
            lat: m.pos ? m.pos.y : null, lon: m.pos ? m.pos.x : null, vel: m.pos ? m.pos.s : null, rumbo: m.pos ? m.pos.c : null,
            satelites: m.pos ? m.pos.sc : null, parametros: m.p || {} })) };
      }
      throw new Error('detalle debe ser resumen, minuto o mensajes');
    });
  },

  async horas_motor(env, a) {
    const dias = rangoFechas(a.desde, a.hasta, MAX_DIAS_HORAS);
    return conSesion(env, async s => {
      const u = await buscarUnidad(env, s, a.maquina);
      const pl = parametroLlave(u);
      const filas = [];
      for (const fecha of dias) {
        const msgs = await mensajesDia(env, s, u.id, fecha);
        if (!msgs.length) { filas.push({ fecha, mensajes: 0 }); continue; }
        const pv = parametroVoltaje(msgs);
        const r = resumir(msgs, pl, pv, null);
        filas.push({ fecha, mensajes: msgs.length, primer_mensaje: horaChile(msgs[0].t, false),
          ultimo_mensaje: horaChile(msgs[msgs.length - 1].t, false), horas_llave: r.horas_llave,
          horas_motor_propias: r.horas_motor_propias, minutos_movimiento: r.minutos.movimiento,
          minutos_llave_sin_movimiento: r.minutos.llave_sin_movimiento, km_recorridos_aprox: r.km_recorridos_aprox,
          parametro_voltaje: pv });
      }
      const suma = k => redondear(filas.reduce((x, f) => x + (f[k] || 0), 0), 2);
      return { maquina: u.nm, id: u.id, horometro_wialon_ahora_h: u.cneh != null ? redondear(Number(u.cneh), 1) : null,
        parametro_llave: pl, total_horas_llave: suma('horas_llave'), total_horas_motor_propias: suma('horas_motor_propias'),
        dias: filas,
        nota: 'horas_llave cuenta como Wialon (llave dada, sin contar huecos de mas de 15 min). horas_motor_propias exige ademas voltaje de carga (13,2 V en 12 V; 26,4 V en 24 V).' };
    });
  },

  async lista_informes(env) {
    return conSesion(env, async s => {
      const d = await wialon(env, 'core/search_items', {
        spec: { itemsType: 'avl_resource', propName: 'sys_name', propValueMask: '*', sortType: 'sys_name' },
        force: 1, flags: 0x1 | 0x2000, from: 0, to: 0 }, s.sid);
      const informes = [];
      for (const r of d.items || []) {
        for (const t of Object.values(r.rep || {})) informes.push({ informe: t.n, id: t.id, tipo: t.ct, recurso: r.nm, id_recurso: r.id });
      }
      informes.sort((x, y) => String(x.informe).localeCompare(String(y.informe)));
      return { total: informes.length, informes };
    });
  },

  async correr_informe(env, a) {
    const dias = rangoFechas(a.desde, a.hasta, MAX_DIAS_INFORME);
    const max = Math.max(1, Math.min(1000, Math.floor(Number(a.max_filas) || 200)));
    return conSesion(env, async s => {
      const d = await wialon(env, 'core/search_items', {
        spec: { itemsType: 'avl_resource', propName: 'sys_name', propValueMask: '*', sortType: 'sys_name' },
        force: 1, flags: 0x1 | 0x2000, from: 0, to: 0 }, s.sid);
      const plantillas = [];
      for (const r of d.items || []) for (const t of Object.values(r.rep || {})) plantillas.push({ r, t });
      const q = normalizar(a.informe);
      let elegidas = plantillas.filter(x => normalizar(x.t.n) === q);
      if (!elegidas.length) elegidas = plantillas.filter(x => normalizar(x.t.n).includes(q));
      if (!elegidas.length) throw new Error(`no hay ningun informe que se llame "${a.informe}". Usa lista_informes.`);
      if (elegidas.length > 1) throw new Error(`"${a.informe}" calza con varios informes: ${elegidas.map(x => `${x.t.n} (${x.r.nm})`).join(' | ')}`);
      const { r, t } = elegidas[0];
      const u = await buscarUnidad(env, s, a.maquina);
      const desde = inicioDiaChile(dias[0]);
      const hasta = inicioDiaChile(sumarDias(dias[dias.length - 1], 1)) - 1;
      const celda = c => (c && typeof c === 'object') ? (c.t ?? c.v ?? JSON.stringify(c)) : c;
      try {
        const res = await wialon(env, 'report/exec_report', { reportResourceId: r.id, reportTemplateId: t.id,
          reportObjectId: u.id, reportObjectSecId: 0, interval: { from: desde, to: hasta, flags: 0 } }, s.sid);
        const rr = res.reportResult || {};
        const tablas = [];
        for (let i = 0; i < (rr.tables || []).length; i++) {
          const tb = rr.tables[i];
          const n = Math.min(tb.rows || 0, max);
          let filas = [];
          if (n > 0) {
            const plano = [];
            const agregar = (lista, nivel) => {
              for (const f of lista || []) {
                plano.push({ nivel, celdas: (f.c || []).map(celda) });
                if (f.r) agregar(f.r, nivel + 1);
              }
            };
            if ((tb.level || 1) > 1) {
              const rows = await wialon(env, 'report/select_result_rows', { tableIndex: i,
                config: { type: 'range', data: { from: 0, to: n - 1, level: tb.level } } }, s.sid);
              agregar(rows, 0);
            } else {
              const rows = await wialon(env, 'report/get_result_rows', { tableIndex: i, indexFrom: 0, indexTo: n - 1 }, s.sid);
              agregar(rows, 0);
            }
            filas = plano.slice(0, max * 5).map(f => (f.nivel ? [`${'  '.repeat(f.nivel)}`, ...f.celdas] : f.celdas));
          }
          tablas.push({ tabla: tb.label || tb.name, columnas: tb.header, filas_totales: tb.rows,
            filas_mostradas: filas.length, total: tb.total ? tb.total.map(celda) : undefined, filas });
        }
        const estadisticas = (rr.stats || []).map(x => Array.isArray(x) ? x.map(celda) : x);
        return { informe: t.n, recurso: r.nm, maquina: u.nm, desde: dias[0], hasta: dias[dias.length - 1], estadisticas, tablas };
      } finally {
        await wialon(env, 'report/cleanup_result', {}, s.sid).catch(() => {});
      }
    });
  },
};

// ---------------------------------------------------------------------------
// Protocolo MCP (HTTP "streamable", respuestas JSON, sin estado)
// ---------------------------------------------------------------------------
const VERSIONES_MCP = ['2025-06-18', '2025-03-26', '2024-11-05'];
const INSTRUCCIONES = 'Conector de SOLO LECTURA a Wialon (GPS de la flota de Cosecha Mecanizada CYH). Todas las horas y fechas son de Chile (America/Santiago). ' +
  'Para nombres exactos usa lista_maquinas. "llave" es el sensor de contacto (normalmente io_239); "horas_motor_propias" exige llave y voltaje de carga. ' +
  'No puede cambiar nada en Wialon.';

function respuestaRpc(id, result) { return { jsonrpc: '2.0', id, result }; }
function errorRpc(id, code, message) { return { jsonrpc: '2.0', id: id ?? null, error: { code, message } }; }

async function atender(env, msg) {
  if (!msg || msg.jsonrpc !== '2.0' || typeof msg.method !== 'string') return errorRpc(msg && msg.id, -32600, 'peticion invalida');
  const esNotificacion = msg.id === undefined || msg.id === null;
  const { method, params = {} } = msg;
  if (esNotificacion) return null;   // notifications/initialized, cancelled, etc.
  switch (method) {
    case 'initialize': {
      const pedida = params.protocolVersion;
      return respuestaRpc(msg.id, {
        protocolVersion: VERSIONES_MCP.includes(pedida) ? pedida : VERSIONES_MCP[0],
        capabilities: { tools: { listChanged: false } },
        serverInfo: { name: 'wialon-cyh', title: 'Wialon CYH (solo lectura)', version: VERSION },
        instructions: INSTRUCCIONES,
      });
    }
    case 'ping': return respuestaRpc(msg.id, {});
    case 'tools/list': return respuestaRpc(msg.id, { tools: HERRAMIENTAS });
    case 'resources/list': return respuestaRpc(msg.id, { resources: [] });
    case 'prompts/list': return respuestaRpc(msg.id, { prompts: [] });
    case 'tools/call': {
      const accion = ACCIONES[params.name];
      if (!accion) return errorRpc(msg.id, -32602, `herramienta desconocida: ${params.name}`);
      try {
        const r = await accion(env, params.arguments || {});
        return respuestaRpc(msg.id, { content: [{ type: 'text', text: JSON.stringify(r) }] });
      } catch (e) {
        return respuestaRpc(msg.id, { isError: true, content: [{ type: 'text', text: `Error: ${String((e && e.message) || e)}` }] });
      }
    }
    default: return errorRpc(msg.id, -32601, `metodo no soportado: ${method}`);
  }
}

function json(estado, cuerpo) {
  return new Response(JSON.stringify(cuerpo), { status: estado, headers: { 'Content-Type': 'application/json; charset=utf-8' } });
}

function texto(estado, t) {
  return new Response(t, { status: estado, headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
}

function mismaClave(a, b) {
  a = String(a || ''); b = String(b || '');
  let dif = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) dif |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return dif === 0;
}

export default {
  async fetch(peticion, env) {
    const url = new URL(peticion.url);
    const m = /^\/(mcp|prueba)\/([^/]+)\/?$/.exec(url.pathname);
    if (!m) return texto(404, 'No encontrado');
    const clave = String(env.CLAVE_CONECTOR || '');
    if (clave.length < 24) return texto(503, 'Falta el secreto CLAVE_CONECTOR en Cloudflare, o tiene menos de 24 caracteres.');
    if (!mismaClave(decodeURIComponent(m[2]), clave)) return texto(404, 'No encontrado');

    if (m[1] === 'prueba') {
      try {
        const n = await conSesion(env, async s => (await unidades(env, s)).length);
        return texto(200, `OK: Wialon respondio. Maquinas visibles: ${n}. Version ${VERSION}. Hora de Chile: ${horaChile(Date.now() / 1000)}.`);
      } catch (e) {
        return texto(502, `ERROR: ${String((e && e.message) || e)}`);
      }
    }

    if (peticion.method !== 'POST') return new Response(null, { status: 405, headers: { Allow: 'POST' } });
    let cuerpo;
    try { cuerpo = await peticion.json(); } catch (e) { return json(400, errorRpc(null, -32700, 'JSON invalido')); }
    if (Array.isArray(cuerpo)) {
      const salidas = (await Promise.all(cuerpo.map(x => atender(env, x)))).filter(Boolean);
      return salidas.length ? json(200, salidas) : new Response(null, { status: 202 });
    }
    const salida = await atender(env, cuerpo);
    return salida ? json(200, salida) : new Response(null, { status: 202 });
  },
};
