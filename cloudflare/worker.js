// Worker de Cloudflare "disparador-reporte": lanza a la hora exacta los
// workflows de GitHub (los horarios propios de GitHub se atrasan horas), y
// recibe las confirmaciones de campo de la pagina (POST /confirmar).
// Instrucciones y reglas en CLAUDE.md ("Reporte diario por correo").
//
// Cloudflare programa en UTC; Chile cambia de horario, por eso cada horario
// esta dos veces (verano UTC-3 e invierno UTC-4) y el Worker lanza solo el
// que calza con la hora real de Chile.
//
// Secretos del Worker (los carga el usuario en Cloudflare; nunca en este archivo,
// el repositorio ni el chat):
//   GITHUB_TOKEN  token fine-grained solo del repositorio reporte-hectareas,
//                 permiso Actions: Read and write.
//   PIN_EDICION   PIN unico para guardar desde las paginas (26-oct-2026): todos
//                 los guardados (confirmar, equivalencias, actualizar, Operacion,
//                 Agenda) lo piden; sin el PIN correcto no se guarda nada.
//   WIALON_TOKEN  token de Wialon de SOLO LECTURA (29-oct-2026) para GET /gps: la
//                 ultima posicion de las maquinas al abrir la app. Nunca sale del
//                 Worker (la pagina solo recibe las posiciones).
//   CLAVE_CLIENTES clave al azar (10-nov-2026) para que el correo diario de GitHub
//                 lea los correos de los clientes (GET /clientes); la misma va como
//                 secreto CLAVE_CLIENTES en GitHub.
//
// Planilla de Google "Operación CYH" (4-nov-2026): no necesita secretos nuevos. Su
// Apps Script manda las celdas editadas a POST /hoja con el PIN, y registra aqui
// (con el PIN) la direccion de su aplicacion web y una clave al azar que el mismo
// genera; quedan en D1 (meta planilla_url / planilla_clave) y el Worker las usa
// para escribir en la planilla cada guardado de la app.

const REPO = 'jpfernandez428/reporte-hectareas';

// Hora de Chile (HH:MM) -> workflow que se lanza. Cron Triggers del Worker:
//   30 3,4 * * *    (00:30 de Chile: corrida de la noche)
//   30 10,11 * * *  (07:30: correo; se arma y sale a las 07:45)
//   0 12,13 * * *   (09:00: aviso de atraso)
// (La revision de la planilla del Drive cada 30 min quedo apagada el 26-oct-2026:
//  la pagina Operacion es la fuente. Si el Cron "*/30 * * * *" sigue en
//  Cloudflare, no hace nada; se puede borrar.)
const TAREAS = {
  '00:30': { workflow: 'diario.yml', inputs: {} },               // corrida de la noche
  '07:30': { workflow: 'correo.yml', inputs: { modo: 'diario' } }, // arma el correo y lo envia a las 07:45
  '09:00': { workflow: 'correo.yml', inputs: { modo: 'diario' } }, // aviso si la corrida viene atrasada
};

const CRON_PLANILLA = '*/30 * * * *';  // apagado (26-oct-2026): no lanza nada

function horaChile(fecha) {
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: 'America/Santiago', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(fecha);
}

async function lanzar(env, tarea) {
  const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${tarea.workflow}/dispatches`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: 'application/vnd.github+json',
      'User-Agent': 'disparador-reporte',
    },
    body: JSON.stringify({ ref: 'main', inputs: tarea.inputs }),
  });
  if (r.status !== 204) {
    throw new Error(`GitHub respondio ${r.status} al lanzar ${tarea.workflow}: ${await r.text()}`);
  }
}

// Confirmaciones de la pagina (trabajo sin geocerca): la pagina hace POST a
// /confirmar y el Worker lanza confirmar.yml. Abierto, sin clave (regla del
// usuario, 21-oct-2026): solo se validan los datos. Solo acepta llamadas desde
// la pagina publicada.
const ORIGEN_PAGINA = 'https://jpfernandez428.github.io';
const CORS = {
  'Access-Control-Allow-Origin': ORIGEN_PAGINA,
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type',
};

// PIN de edicion: comparacion en tiempo constante; con PIN incorrecto se
// espera 1 s antes de responder (frena intentos seguidos).
async function revisarPin(datos, env) {
  if (!env.PIN_EDICION) return responder(500, { error: 'falta configurar el PIN en Cloudflare' });
  const a = new TextEncoder().encode(String((datos && datos.pin) || ''));
  const b = new TextEncoder().encode(String(env.PIN_EDICION));
  let distinto = a.length !== b.length ? 1 : 0;
  for (let i = 0; i < b.length; i++) distinto |= (a[i] || 0) ^ b[i];
  if (distinto) {
    await new Promise(r => setTimeout(r, 1000));
    return responder(403, { error: 'pin' });
  }
  return null;
}

async function leerCuerpo(peticion) {
  try { return await peticion.json(); } catch { return null; }
}

function responder(estado, cuerpo) {
  return new Response(JSON.stringify(cuerpo), { status: estado, headers: { ...CORS, 'Content-Type': 'application/json' } });
}

async function confirmar(datos, env, ctx) {
  const accion = String(datos.accion || '');
  const inputs = { accion };
  if (accion === 'campo' || accion === 'ninguno') {
    const lat = Number(datos.lat), lon = Number(datos.lon);
    if (!(lat > -56 && lat < -17 && lon > -76 && lon < -66)) return responder(400, { error: 'coordenadas' });
    inputs.lat = lat.toFixed(6); inputs.lon = lon.toFixed(6);
    if (accion === 'campo') {
      const campo = String(datos.campo || '').trim();
      if (!campo || campo.length > 80) return responder(400, { error: 'campo' });
      inputs.campo = campo;
      if (datos.planilla) inputs.planilla = String(datos.planilla).slice(0, 80);  // equivalencia sola
    }
  } else if (accion === 'maquina' || accion === 'deshacer_maquina') {
    const maquina = String(datos.maquina || '').trim();
    if (!maquina || maquina.length > 80) return responder(400, { error: 'maquina' });
    inputs.maquina = maquina;
    if (accion === 'maquina') {
      const valor = String(datos.valor || '').trim();
      if (!(valor === 'cyh' || valor.startsWith('campo'))) return responder(400, { error: 'valor' });
      inputs.campo = valor.slice(0, 90);
      inputs.planilla = String(datos.planilla || '').slice(0, 80);
    }
  } else if (accion === 'equivalencia' || accion === 'borrar_equivalencia') {
    const nombre = String(datos.planilla || '').trim(), campo = String(datos.campo || '').trim();
    if (!nombre || nombre.length > 80 || campo.length > 80 || (accion === 'equivalencia' && !campo)) return responder(400, { error: 'equivalencia' });
    inputs.planilla = nombre; inputs.campo = campo;
  } else if (accion === 'deshacer') {
    const id = String(datos.id || '');
    if (!/^\d{14}$/.test(id)) return responder(400, { error: 'id' });
    inputs.id = id;
  } else {
    return responder(400, { error: 'accion' });
  }
  let db = null;
  try { db = await base(env); } catch (e) { db = null; }
  if (!db) {
    await lanzar(env, { workflow: 'confirmar.yml', inputs });
    return responder(200, { ok: true, d1: false });
  }
  // Queda registrado al instante en D1 (las paginas lo muestran) y se copia a GitHub desde la cola.
  const id = 'c' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
  await db.batch([
    db.prepare('INSERT INTO acciones (id, ts, tipo, datos) VALUES (?, ?, ?, ?)').bind(id, Date.now(), accion, JSON.stringify(inputs)),
    db.prepare('INSERT OR REPLACE INTO copias (id, ts, workflow, inputs) VALUES (?, ?, ?, ?)').bind(id, Date.now(), 'confirmar.yml', JSON.stringify(inputs)),
    db.prepare("UPDATE meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k = 'version'"),
  ]);
  ctx.waitUntil(copiarPendientes(env, db, id).catch(() => {}));  // copia a GitHub al tiro
  return responder(200, { ok: true, d1: true, id, copia: id });
}

// ---------------------------------------------------------------------------
// Base de datos D1 (binding "DB", pedido del usuario 27-oct-2026): guardar al
// INSTANTE. D1 tiene una sola copia principal: lo guardado se ve al tiro en la
// siguiente lectura desde cualquier celular (KV puede tardar hasta 1 min).
// Las tablas se crean solas; la primera vez se carga la operacion publicada.
// Cada guardado se copia a GitHub (operacion.yml / confirmar.yml) desde una
// cola que se reintenta sola si GitHub falla. Sin DB, todo sigue como antes
// (solo GitHub).
// ---------------------------------------------------------------------------
const URL_OPERACION_PUBLICADA = 'https://jpfernandez428.github.io/reporte-hectareas/datos/operacion.json';
const CAMPOS_FILA = ['implemento', 'operador', 'campo', 'desde', 'destino'];
const NOMBRES_CAMPO = { implemento: 'Implemento', operador: 'Operador', campo: 'Campo', desde: 'Desde', destino: 'Próximo destino' };
let BASE_LISTA = false;

async function base(env) {
  if (!env.DB) return null;
  if (!BASE_LISTA) {
    await env.DB.batch([
      env.DB.prepare('CREATE TABLE IF NOT EXISTS operacion (maquina TEXT PRIMARY KEY, implemento TEXT, operador TEXT, campo TEXT, desde TEXT, destino TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS cambios (n INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, guardado TEXT, maquina TEXT, cambio TEXT, antes TEXT, despues TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS copias (id TEXT PRIMARY KEY, ts INTEGER, workflow TEXT, inputs TEXT, intentos INTEGER DEFAULT 0, ok INTEGER DEFAULT 0, error TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS acciones (id TEXT PRIMARY KEY, ts INTEGER, tipo TEXT, datos TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS agenda (id TEXT PRIMARY KEY, datos TEXT, ts INTEGER)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS agenda_cambios (n INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, guardado TEXT, trabajo TEXT, cambio TEXT, antes TEXT, despues TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS ha_aprox (clave TEXT PRIMARY KEY, campo TEXT, labor TEXT, ha TEXT, ts INTEGER, origen TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS clientes (clave TEXT PRIMARY KEY, campo TEXT, cliente TEXT, nombre1 TEXT, correo1 TEXT, nombre2 TEXT, correo2 TEXT, ts INTEGER, origen TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS clientes_cambios (n INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, campo TEXT, cambio TEXT, antes TEXT, despues TEXT, origen TEXT)'),
      env.DB.prepare('CREATE TABLE IF NOT EXISTS conflictos (n INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, maquina TEXT, cambio TEXT, otro_valor TEXT, otro_origen TEXT, otro_ts INTEGER, valor TEXT, origen TEXT, revisado INTEGER DEFAULT 0)'),
    ]);
    // Origen de cada cambio (App o Planilla, 4-nov-2026); falla sin dano si la columna ya existe.
    await env.DB.prepare('ALTER TABLE cambios ADD COLUMN origen TEXT').run().catch(() => {});
    const sembrado = await env.DB.prepare("SELECT v FROM meta WHERE k = 'sembrado'").first();
    if (!sembrado) {
      // Primera vez: la operacion publicada en GitHub pasa a la base.
      const r = await fetch(URL_OPERACION_PUBLICADA + '?x=' + Date.now(), { cf: { cacheTtl: 0 } });
      if (!r.ok) throw new Error('no se pudo leer la operacion publicada');
      const op = await r.json();
      const filas = Object.entries(op.maquinas || {}).map(([m, x]) => env.DB.prepare(
        'INSERT OR REPLACE INTO operacion (maquina, implemento, operador, campo, desde, destino) VALUES (?, ?, ?, ?, ?, ?)')
        .bind(m, x.implemento || '', x.operador || '', x.campo || '', x.desde || '', x.destino || ''));
      await env.DB.batch([...filas,
        env.DB.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('version', '1')"),
        env.DB.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('actualizado', ?)").bind(op.actualizado || ''),
        env.DB.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('sembrado', ?)").bind(String(Date.now()))]);
    }
    const agendaSembrada = await env.DB.prepare("SELECT v FROM meta WHERE k = 'agenda_sembrada'").first();
    if (!agendaSembrada) {
      // Primera vez con la Agenda: los trabajos publicados en GitHub pasan a la base.
      const r = await fetch(URL_AGENDA_PUBLICADA + '?x=' + Date.now(), { cf: { cacheTtl: 0 } });
      const ag = r.ok ? await r.json() : { trabajos: {} };
      const filas = Object.values(ag.trabajos || {}).map(t => env.DB.prepare('INSERT OR REPLACE INTO agenda (id, datos, ts) VALUES (?, ?, ?)')
        .bind(t.id, JSON.stringify(t), Date.now()));
      await env.DB.batch([...filas, env.DB.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('agenda_sembrada', ?)").bind(String(Date.now()))]);
    }
    BASE_LISTA = true;
  }
  return env.DB;
}

const horaChileLarga = t => new Intl.DateTimeFormat('es-CL', { timeZone: 'America/Santiago', day: '2-digit', month: '2-digit', year: 'numeric',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(t)).replace(/\//g, '-').replace(',', '');

async function estadoBase(db) {
  const [filas, v, act, cambios, pend, agenda, agendaCambios, ha, conflictos, hoja] = await Promise.all([
    db.prepare('SELECT * FROM operacion').all(),
    db.prepare("SELECT v FROM meta WHERE k = 'version'").first(),
    db.prepare("SELECT v FROM meta WHERE k = 'actualizado'").first(),
    db.prepare('SELECT ts, guardado, maquina, cambio, antes, despues, origen FROM cambios ORDER BY n DESC LIMIT 100').all(),
    db.prepare('SELECT COUNT(*) AS n FROM copias WHERE ok = 0').first(),
    db.prepare('SELECT datos FROM agenda').all(),
    db.prepare('SELECT ts, guardado, trabajo, cambio, antes, despues FROM agenda_cambios ORDER BY n DESC LIMIT 100').all(),
    db.prepare('SELECT campo, labor, ha, ts, origen FROM ha_aprox ORDER BY campo, labor').all(),
    db.prepare('SELECT * FROM conflictos WHERE revisado = 0 ORDER BY n DESC LIMIT 30').all(),
    db.prepare("SELECT k, v FROM meta WHERE k IN ('planilla_url', 'planilla_envio')").all(),
  ]);
  const h = Object.fromEntries(hoja.results.map(r => [r.k, r.v]));
  const maquinas = {};
  for (const f of filas.results) maquinas[f.maquina] = Object.fromEntries(CAMPOS_FILA.map(k => [k, f[k] || '']));
  return { ok: true, d1: true, version: Number((v && v.v) || 0), actualizado: (act && act.v) || '', maquinas,
           cambios: cambios.results, copias_pendientes: (pend && pend.n) || 0,
           agenda: agenda.results.map(r => JSON.parse(r.datos)), agenda_cambios: agendaCambios.results,
           ha_aprox: ha.results, conflictos: conflictos.results,
           planilla: { conectada: !!h.planilla_url, envio: h.planilla_envio ? JSON.parse(h.planilla_envio) : null } };
}

// Copias a GitHub pendientes (se reintentan en cada consulta, como maximo 1 por minuto cada una).
async function copiarPendientes(env, db, soloId) {
  const lista = soloId
    ? (await db.prepare('SELECT * FROM copias WHERE id = ?').bind(soloId).all()).results
    : (await db.prepare('SELECT * FROM copias WHERE ok = 0 AND ts < ? ORDER BY ts LIMIT 5').bind(Date.now() - 60000).all()).results;
  for (const c of lista) {
    try {
      await lanzar(env, { workflow: c.workflow, inputs: JSON.parse(c.inputs) });
      await db.prepare('UPDATE copias SET ok = 1, intentos = intentos + 1, error = NULL WHERE id = ?').bind(c.id).run();
    } catch (e) {
      await db.prepare('UPDATE copias SET intentos = intentos + 1, ts = ?, error = ? WHERE id = ?').bind(Date.now(), String(e.message || e).slice(0, 300), c.id).run();
    }
  }
}

// Pagina Operacion: "Guardar" manda las filas (completas) que cambiaron.
// origen: 'App' (la app) o 'Planilla' (la planilla de Google, via POST /hoja).
async function guardarOperacion(datos, env, ctx, origen = 'App') {
  const r = await aplicarOperacion(datos, env, ctx, origen);
  return responder(r.estado || 200, r.cuerpo);
}
async function aplicarOperacion(datos, env, ctx, origen) {
  const mal = error => ({ estado: 400, cuerpo: { error } });
  const cambios = Array.isArray(datos.cambios) ? datos.cambios : null;
  if (!cambios || !cambios.length || cambios.length > 150) return mal('cambios');
  const limpio = [];
  for (const c of cambios) {
    const fila = {};
    for (const k of ['maquina', ...CAMPOS_FILA]) {
      const v = String((c && c[k]) || '').trim();
      if (v.length > 80) return mal(k);
      fila[k] = v;
    }
    if (!fila.maquina) return mal('maquina');
    if (fila.desde && !/^\d{4}-\d{2}-\d{2}$/.test(fila.desde)) return mal('desde');
    limpio.push(fila);
  }
  const texto = JSON.stringify(limpio);
  if (texto.length > 60000) return mal('demasiados cambios');
  const id = /^[a-z0-9]{8,40}$/.test(String(datos.id || '')) ? String(datos.id) : 'w' + Date.now().toString(36);
  const recibido = Date.now();
  const copia = { workflow: 'operacion.yml', inputs: { cambios: JSON.stringify(limpio.map(f => ({ ...f, origen }))), id, recibido: String(recibido) } };
  let db = null;
  try { db = await base(env); } catch (e) { db = null; }
  if (!db) {
    // Sin base de datos: como antes (solo GitHub, 1 a 3 minutos).
    await lanzar(env, copia);
    return { cuerpo: { ok: true, d1: false, filas: Object.fromEntries(limpio.map(f => [f.maquina, f])) } };
  }
  // 1) Guardar al instante en D1 (con el historial de cambios y su origen).
  const marcas = limpio.map(() => '?').join(',');
  const actuales = {};
  for (const r of (await db.prepare(`SELECT * FROM operacion WHERE maquina IN (${marcas})`).bind(...limpio.map(f => f.maquina)).all()).results) actuales[r.maquina] = r;
  // Un operador en una sola maquina (regla del usuario 4-dic-2026), este donde este (tambien en
  // Taller). Mismo operador = mismo nombre sin mayusculas, tildes ni espacios. Se rechaza el
  // guardado que PONE un operador que quedaria tambien en otra maquina; lo que ya estaba antes
  // no se bloquea. La app manda juntas las dos maquinas cuando se elige "Mover".
  const final = {};
  for (const r of (await db.prepare('SELECT maquina, operador FROM operacion').all()).results) final[r.maquina] = r.operador || '';
  for (const f of limpio) final[f.maquina] = f.operador || '';
  for (const f of limpio) {
    const k = claveCampo(f.operador);
    if (!k || k === claveCampo((actuales[f.maquina] || {}).operador)) continue;
    const otras = Object.keys(final).filter(m => m !== f.maquina && claveCampo(final[m]) === k);
    if (otras.length) return mal(`${f.operador} ya está en ${otras.join(' y ')}. Para moverlo a ${f.maquina}, elige «Mover» en la app (o quita primero el operador de esa máquina).`);
  }
  // Ultimo cambio de cada dato en los 2 min anteriores (para avisar si el otro lado lo cambio recien).
  const recientes = {};
  for (const r of (await db.prepare(`SELECT maquina, cambio, ts, origen, despues FROM cambios WHERE ts > ? AND maquina IN (${marcas}) ORDER BY n`)
    .bind(recibido - MS_CONFLICTO, ...limpio.map(f => f.maquina)).all()).results) recientes[r.maquina + '|' + r.cambio] = r;
  const sentencias = [];
  let nConflictos = 0;
  for (const f of limpio) {
    const antes = actuales[f.maquina] || {};
    if (f.campo !== (antes.campo || '') && f.desde === (antes.desde || '')) f.desde = '';  // cambio de campo: Desde automatico
    for (const k of CAMPOS_FILA) {
      const a = antes[k] || '', d = f[k] || '';
      if (a === d) continue;
      const ta = k === 'desde' ? (a || 'automática') : a, td = k === 'desde' ? (d || 'automática') : d;
      sentencias.push(db.prepare('INSERT INTO cambios (ts, guardado, maquina, cambio, antes, despues, origen) VALUES (?, ?, ?, ?, ?, ?, ?)')
        .bind(recibido, id, f.maquina, NOMBRES_CAMPO[k], ta, td, origen));
      const u = recientes[f.maquina + '|' + NOMBRES_CAMPO[k]];
      if (u && (u.origen || 'App') !== origen && u.despues !== td) {
        // Mismo dato cambiado en la app y en la planilla en menos de 2 min: gana este (el ultimo), con aviso.
        nConflictos++;
        sentencias.push(db.prepare('INSERT INTO conflictos (ts, maquina, cambio, otro_valor, otro_origen, otro_ts, valor, origen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)')
          .bind(recibido, f.maquina, NOMBRES_CAMPO[k], u.despues, u.origen || 'App', u.ts, td, origen));
      }
    }
    sentencias.push(db.prepare('INSERT OR REPLACE INTO operacion (maquina, implemento, operador, campo, desde, destino) VALUES (?, ?, ?, ?, ?, ?)')
      .bind(f.maquina, f.implemento, f.operador, f.campo, f.desde, f.destino));
  }
  sentencias.push(db.prepare("UPDATE meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k = 'version'"));
  sentencias.push(db.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('actualizado', ?)").bind(horaChileLarga(recibido)));
  sentencias.push(db.prepare('INSERT OR REPLACE INTO copias (id, ts, workflow, inputs) VALUES (?, ?, ?, ?)')
    .bind(id, recibido, copia.workflow, JSON.stringify({ ...copia.inputs, cambios: JSON.stringify(limpio.map(f => ({ ...f, origen }))) })));
  await db.batch(sentencias);
  // 2) Copia a GitHub (historial, reportes, correo) sin hacer esperar a la pagina.
  ctx.waitUntil(copiarPendientes(env, db, id));
  // 3) Lo guardado en la app se escribe en la planilla de Google (en segundos).
  if (origen === 'App') ctx.waitUntil(enviarAPlanilla(env, db, limpio, recibido, origen).catch(() => {}));
  return { cuerpo: { ...(await estadoBase(db)), id, conflictos_nuevos: nConflictos, filas: Object.fromEntries(limpio.map(f => [f.maquina, f])),
                     ultima: `${horaChileLarga(recibido)} · ${origen}` } };
}

// ---------------------------------------------------------------------------
// Planilla de Google "Operación CYH" sincronizada en los dos sentidos (pedido del
// usuario 4-nov-2026).
//   Planilla -> App: el Apps Script de la planilla manda cada celda editada a
//     POST /hoja (tipo 'operacion': [{maquina, k, valor}]; tipo 'ha': la pestaña
//     Campos completa), con el PIN guardado en las propiedades del script.
//   App -> Planilla: cada guardado de la app se manda a la aplicacion web del
//     script (direccion y clave que el script registra con tipo 'registrar').
//   Gana el ultimo cambio; si el mismo dato se cambio en los dos lados en menos
//   de 2 min queda un aviso en la app (tabla conflictos). El historial guarda el
//   origen (App / Planilla).
// ---------------------------------------------------------------------------
const MS_CONFLICTO = 2 * 60 * 1000;

async function desdeHoja(datos, env, ctx) {
  const tipo = String(datos.tipo || '');
  if (tipo === 'registrar') {
    const url = String(datos.url || ''), clave = String(datos.clave || '');
    if (!/^https:\/\/script\.google\.com\/macros\/s\/[\w-]{20,200}\/exec$/.test(url)) return responder(400, { error: 'url de la aplicación web (debe terminar en /exec)' });
    if (!/^[A-Za-z0-9]{32,100}$/.test(clave)) return responder(400, { error: 'clave' });
    const db = await base(env).catch(() => null);
    if (!db) return responder(503, { error: 'falta la base D1 (binding DB) en Cloudflare' });
    await db.batch([db.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('planilla_url', ?)").bind(url),
                    db.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('planilla_clave', ?)").bind(clave)]);
    return responder(200, { ok: true });
  }
  if (tipo === 'ha') return guardarHa(datos, env, ctx);
  if (tipo === 'clientes_leer') {
    const db = await base(env).catch(() => null);
    if (!db) return responder(503, { error: 'falta la base D1 (binding DB) en Cloudflare' });
    return responder(200, { ok: true, clientes: await leerClientes(db) });
  }
  if (tipo === 'clientes') { const r = await guardarClientes(env, ctx, datos.filas, 'Planilla'); return responder(r.estado || 200, r.cuerpo); }
  if (tipo !== 'operacion') return responder(400, { error: 'tipo' });
  // Celdas editadas -> filas completas (con lo que hay ahora en los demas datos de la maquina).
  const cambios = Array.isArray(datos.cambios) ? datos.cambios.slice(0, 500) : [];
  if (!cambios.length) return responder(400, { error: 'cambios' });
  const db = await base(env).catch(() => null);
  const actual = {};
  if (db) for (const r of (await db.prepare('SELECT * FROM operacion').all()).results) actual[r.maquina] = r;
  else Object.assign(actual, (await (await fetch(URL_OPERACION_PUBLICADA + '?x=' + Date.now(), { cf: { cacheTtl: 0 } })).json()).maquinas || {});
  const filas = {};
  for (const c of cambios) {
    const m = String((c && c.maquina) || '').trim(), k = String((c && c.k) || '');
    if (!actual[m]) return responder(400, { error: `máquina desconocida: ${m.slice(0, 80)}` });
    if (!CAMPOS_FILA.includes(k)) return responder(400, { error: 'columna' });
    filas[m] = filas[m] || { maquina: m, ...Object.fromEntries(CAMPOS_FILA.map(x => [x, actual[m][x] || ''])) };
    filas[m][k] = String(c.valor ?? '').trim();
  }
  return guardarOperacion({ cambios: Object.values(filas), id: datos.id }, env, ctx, 'Planilla');
}

// Pestaña "Campos" de la planilla: campo + labor -> ha aprox. (llega completa y reemplaza todo).
async function guardarHa(datos, env, ctx) {
  const lista = Array.isArray(datos.filas) ? datos.filas : null;
  if (!lista || lista.length > 300) return responder(400, { error: 'filas' });
  const nuevo = {};
  for (const x of lista) {
    const campo = textoCorto(x && x.campo, 80), labor = textoCorto(x && x.labor, 60), ha = textoCorto(x && x.ha, 10).replace(',', '.');
    if (!campo) continue;
    if (ha && !/^\d{1,5}(\.\d{1,2})?$/.test(ha)) return responder(400, { error: `ha de ${campo}` });
    nuevo[campo + '|' + labor] = { campo, labor, ha };
  }
  const id = /^[a-z0-9]{8,40}$/.test(String(datos.id || '')) ? String(datos.id) : 'h' + Date.now().toString(36);
  const recibido = Date.now();
  const copia = { workflow: 'operacion.yml', inputs: { cambios: JSON.stringify([{ ha_aprox: Object.values(nuevo), origen: 'Planilla' }]), id, recibido: String(recibido) } };
  if (copia.inputs.cambios.length > 60000) return responder(400, { error: 'demasiadas filas' });
  const db = await base(env).catch(() => null);
  if (!db) { await lanzar(env, copia); return responder(200, { ok: true, d1: false }); }
  const antes = {};
  for (const r of (await db.prepare('SELECT * FROM ha_aprox').all()).results) antes[r.clave] = r;
  const sentencias = [db.prepare('DELETE FROM ha_aprox')];
  const nombre = k => k.replace('|', ' · ').replace(/ · $/, '');
  for (const [k, x] of Object.entries(nuevo)) {
    const a = antes[k];
    sentencias.push(db.prepare('INSERT INTO ha_aprox (clave, campo, labor, ha, ts, origen) VALUES (?, ?, ?, ?, ?, ?)')
      .bind(k, x.campo, x.labor, x.ha, a && a.ha === x.ha ? a.ts : recibido, a && a.ha === x.ha ? a.origen : 'Planilla'));
    if ((a ? a.ha : '') !== x.ha) sentencias.push(db.prepare('INSERT INTO cambios (ts, guardado, maquina, cambio, antes, despues, origen) VALUES (?, ?, ?, ?, ?, ?, ?)')
      .bind(recibido, id, nombre(k), 'Ha aprox.', a ? a.ha : '', x.ha, 'Planilla'));
  }
  for (const k of Object.keys(antes)) if (!nuevo[k] && antes[k].ha) sentencias.push(db.prepare('INSERT INTO cambios (ts, guardado, maquina, cambio, antes, despues, origen) VALUES (?, ?, ?, ?, ?, ?, ?)')
    .bind(recibido, id, nombre(k), 'Ha aprox.', antes[k].ha, '', 'Planilla'));
  sentencias.push(db.prepare("UPDATE meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k = 'version'"));
  sentencias.push(db.prepare('INSERT OR REPLACE INTO copias (id, ts, workflow, inputs) VALUES (?, ?, ?, ?)').bind(id, recibido, copia.workflow, JSON.stringify(copia.inputs)));
  await db.batch(sentencias);
  ctx.waitUntil(copiarPendientes(env, db, id));
  return responder(200, { ok: true, d1: true, id, ultima: `${horaChileLarga(recibido)} · Planilla` });
}

// App -> Planilla: escribe las filas guardadas en la aplicacion web del Apps Script.
async function enviarAPlanilla(env, db, filas, ts, origen, tipo = 'operacion') {
  const m = Object.fromEntries((await db.prepare("SELECT k, v FROM meta WHERE k IN ('planilla_url', 'planilla_clave')").all()).results.map(r => [r.k, r.v]));
  if (!m.planilla_url || !m.planilla_clave) return;
  let envio;
  try {
    const r = await fetch(m.planilla_url, { method: 'POST', headers: { 'Content-Type': 'text/plain' }, redirect: 'follow',
      body: JSON.stringify({ clave: m.planilla_clave, tipo, filas, ultima: `${horaChileLarga(ts)} · ${origen}` }) });
    const t = await r.text();
    envio = { ts: Date.now(), ok: r.ok && t.includes('"ok":true'), error: r.ok && t.includes('"ok":true') ? '' : `${r.status} ${t.slice(0, 150)}` };
  } catch (e) { envio = { ts: Date.now(), ok: false, error: String(e.message || e).slice(0, 150) }; }
  await db.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('planilla_envio', ?)").bind(JSON.stringify(envio)).run();
}

// ---------------------------------------------------------------------------
// Correos de los clientes (pedido del usuario 10-nov-2026). PRIVADOS: viven solo
// en D1 y en la planilla "Operación CYH"; nunca en GitHub ni en lo publicado, y
// GET /estado (abierto) no los muestra.
//   POST /clientes (la app, con PIN): {accion: 'leer'} | {accion: 'guardar',
//     campo, cliente, nombre1, correo1, nombre2, correo2} | {accion: 'borrar', campo}.
//   POST /hoja (la planilla, con PIN): tipo 'clientes_leer' | tipo 'clientes'
//     {filas: [{campo, cliente, nombre1, correo1, nombre2, correo2}]}.
//   GET /clientes con "Authorization: Bearer <CLAVE_CLIENTES>": el correo diario.
// Una fila por campo: cliente (empresa) y hasta 2 contactos (nombre y correo; el 2
// es opcional). El reporte va a los correos de los dos. Un campo se identifica sin
// mayusculas, tildes ni espacios ("mercofrut" = MERCOFRUT). Todo vacio = se borra.
// ---------------------------------------------------------------------------
const claveCampo = t => String(t || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]/g, '');
const RE_CORREO = /^[^\s@,;<>"'()]+@[^\s@,;<>"'()]+\.[a-z]{2,}$/i;
const DATOS_CLIENTE = { cliente: 'Cliente', nombre1: 'Contacto 1 – Nombre', correo1: 'Contacto 1 – Correo', nombre2: 'Contacto 2 – Nombre', correo2: 'Contacto 2 – Correo' };
function limpiarCliente(x) {
  const campo = String((x && x.campo) || '').trim();
  if (!campo || campo.length > 80 || !claveCampo(campo)) return { error: 'campo' };
  const l = { campo };
  for (const k of Object.keys(DATOS_CLIENTE)) {
    let v = String((x && x[k]) || '').trim();
    if (k.startsWith('correo')) {
      v = v.toLowerCase();
      if (v && (v.length > 120 || !RE_CORREO.test(v))) return { error: `${DATOS_CLIENTE[k]} no válido: ${v.slice(0, 60)}` };
    } else if (v.length > 120) return { error: `${DATOS_CLIENTE[k]}: muy largo` };
    l[k] = v;
  }
  return l;
}
async function leerClientes(db) {
  return (await db.prepare('SELECT campo, cliente, nombre1, correo1, nombre2, correo2, ts, origen FROM clientes ORDER BY campo').all()).results
    .map(r => ({ ...r, correos: [r.correo1, r.correo2].filter(Boolean).join(', ') }));
}
// Guarda (o borra) filas; devuelve {estado, cuerpo}. origen: 'App' o 'Planilla'.
async function guardarClientes(env, ctx, filas, origen) {
  const db = await base(env).catch(() => null);
  if (!db) return { estado: 503, cuerpo: { error: 'falta la base D1 (binding DB) en Cloudflare' } };
  if (!Array.isArray(filas) || !filas.length || filas.length > 100) return { estado: 400, cuerpo: { error: 'filas' } };
  const ts = Date.now(), sentencias = [], enviar = [];
  for (const x of filas) {
    const l = limpiarCliente(x);
    if (l.error) return { estado: 400, cuerpo: { error: l.error } };
    const k = claveCampo(l.campo);
    const a = (await db.prepare('SELECT * FROM clientes WHERE clave = ?').bind(k).first()) || null;
    const campo = a ? a.campo : l.campo;  // se mantiene como se escribio la primera vez
    let cambio = false;
    for (const d of Object.keys(DATOS_CLIENTE)) {
      const antes = (a && a[d]) || '', despues = l[d] || '';
      if (antes === despues) continue;
      cambio = true;
      sentencias.push(db.prepare('INSERT INTO clientes_cambios (ts, campo, cambio, antes, despues, origen) VALUES (?, ?, ?, ?, ?, ?)')
        .bind(ts, campo, DATOS_CLIENTE[d], antes, despues, origen));
    }
    if (!cambio) continue;
    if (Object.keys(DATOS_CLIENTE).every(d => !l[d])) sentencias.push(db.prepare('DELETE FROM clientes WHERE clave = ?').bind(k));
    else sentencias.push(db.prepare('INSERT OR REPLACE INTO clientes (clave, campo, cliente, nombre1, correo1, nombre2, correo2, ts, origen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)')
      .bind(k, campo, l.cliente, l.nombre1, l.correo1, l.nombre2, l.correo2, ts, origen));
    enviar.push({ ...l, campo });
  }
  if (sentencias.length) await db.batch(sentencias);
  if (origen === 'App' && sentencias.length) ctx.waitUntil(enviarAPlanilla(env, db, enviar, ts, origen, 'clientes').catch(() => {}));
  return { cuerpo: { ok: true, clientes: await leerClientes(db), ultima: `${horaChileLarga(ts)} · ${origen}` } };
}
async function clientesDesdePagina(datos, env, ctx) {
  const accion = String(datos.accion || '');
  if (accion === 'leer') {
    const db = await base(env).catch(() => null);
    if (!db) return responder(503, { error: 'falta la base D1 (binding DB) en Cloudflare' });
    const cambios = (await db.prepare('SELECT ts, campo, cambio, antes, despues, origen FROM clientes_cambios ORDER BY n DESC LIMIT 100').all()).results;
    return responder(200, { ok: true, clientes: await leerClientes(db), cambios });
  }
  if (accion === 'guardar' || accion === 'borrar') {
    const fila = accion === 'borrar' ? { campo: datos.campo } : Object.fromEntries(['campo', ...Object.keys(DATOS_CLIENTE)].map(k => [k, datos[k]]));
    const r = await guardarClientes(env, ctx, [fila], 'App');
    return responder(r.estado || 200, r.cuerpo);
  }
  return responder(400, { error: 'accion' });
}
// Comparacion en tiempo constante (claves).
function mismaClave(a, b) {
  const x = new TextEncoder().encode(String(a)), y = new TextEncoder().encode(String(b));
  let d = x.length ^ y.length;
  for (let i = 0; i < y.length; i++) d |= (x[i] || 0) ^ y[i];
  return d === 0;
}

// Aviso de conflicto revisado en la app ({n} o {todos: true}).
async function conflictoRevisado(datos, env) {
  const db = await base(env).catch(() => null);
  if (!db) return responder(503, { error: 'sin base D1' });
  const n = Number(datos.n);
  await db.batch([datos.todos ? db.prepare('UPDATE conflictos SET revisado = 1') : db.prepare('UPDATE conflictos SET revisado = 1 WHERE n = ?').bind(Number.isInteger(n) ? n : -1),
                  db.prepare("UPDATE meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k = 'version'")]);
  return responder(200, await estadoBase(db));
}

// ---------------------------------------------------------------------------
// Agenda de trabajos (pedido del usuario 29-oct-2026): la pagina manda el
// trabajo completo (crear o editar) o {borrar: id}. Con D1 queda al instante,
// con su historial de cambios; la copia a GitHub va por agenda.yml (agenda.py).
// ---------------------------------------------------------------------------
const URL_AGENDA_PUBLICADA = 'https://jpfernandez428.github.io/reporte-hectareas/datos/agenda.json';
const ESTADOS_AGENDA = ['por_confirmar', 'confirmado', 'en_curso', 'terminado'];
const NOMBRES_AGENDA = { campo: 'Campo', labor: 'Labor', inicio: 'Inicio', termino: 'Término (a mano)', ha: 'Hectáreas',
  cuarteles: 'Cuarteles', necesita: 'Qué se necesita', estado: 'Estado', notas: 'Notas', maquinas: 'Máquinas', operadores: 'Operadores' };
const textoCorto = (v, largo) => String(v ?? '').replace(/\s+/g, ' ').trim().slice(0, largo);
const fechaOk = v => !v || /^\d{4}-\d{2}-\d{2}$/.test(v);
// Trabajo limpio (mismas reglas que agenda.py) o null si no sirve.
function limpiarTrabajo(t) {
  if (!t || typeof t !== 'object' || !/^[a-z0-9]{6,30}$/.test(String(t.id || ''))) return null;
  const lista = (v, largo) => (Array.isArray(v) ? v : []).slice(0, 30).map(x => textoCorto(x, largo)).filter(Boolean);
  const r = {
    id: String(t.id), campo: textoCorto(t.campo, 80), labor: textoCorto(t.labor, 60),
    inicio: textoCorto(t.inicio, 10), termino: textoCorto(t.termino, 10), termino_previsto: textoCorto(t.termino_previsto, 10),
    ha: textoCorto(t.ha, 10), cuarteles: lista(t.cuarteles, 80),
    necesita: (Array.isArray(t.necesita) ? t.necesita : []).slice(0, 10).map(x => ({ tipo: textoCorto(x && x.tipo, 40), cantidad: Math.max(1, Math.min(50, parseInt(x && x.cantidad, 10) || 1)) })).filter(x => x.tipo),
    estado: ESTADOS_AGENDA.includes(t.estado) ? t.estado : 'por_confirmar', notas: textoCorto(t.notas, 1000),
    maquinas: lista(t.maquinas, 80), operadores: lista(t.operadores, 80), creado: textoCorto(t.creado, 20),
  };
  if (!r.campo || !r.inicio || !fechaOk(r.inicio) || !fechaOk(r.termino) || !fechaOk(r.termino_previsto)) return null;
  if (r.ha && !/^\d{1,5}([.,]\d{1,2})?$/.test(r.ha)) return null;
  return r;
}
const textoAgenda = (k, v) => Array.isArray(v) ? (k === 'necesita' ? v.map(x => `${x.cantidad} ${x.tipo}`).join(', ') : v.join(', ')) : String(v || '');

async function guardarAgenda(datos, env, ctx) {
  const id = /^[a-z0-9]{8,40}$/.test(String(datos.id || '')) ? String(datos.id) : 'a' + Date.now().toString(36);
  const borrar = datos.borrar ? String(datos.borrar) : '';
  const trabajo = borrar ? null : limpiarTrabajo(datos.trabajo);
  if (borrar ? !/^[a-z0-9]{6,30}$/.test(borrar) : !trabajo) return responder(400, { error: 'trabajo' });
  const recibido = Date.now();
  const copia = { workflow: 'agenda.yml', inputs: { trabajo: borrar ? JSON.stringify({ borrar }) : JSON.stringify(trabajo), id, recibido: String(recibido) } };
  let db = null;
  try { db = await base(env); } catch (e) { db = null; }
  if (!db) {
    await lanzar(env, copia);
    return responder(200, { ok: true, d1: false });
  }
  const tid = borrar || trabajo.id;
  const fila = await db.prepare('SELECT datos FROM agenda WHERE id = ?').bind(tid).first();
  const antes = fila ? JSON.parse(fila.datos) : null;
  const nombre = t => `${t.campo} · ${t.labor || 'sin labor'}`;
  const sentencias = [];
  const anotar = (cambio, a, d) => sentencias.push(db.prepare('INSERT INTO agenda_cambios (ts, guardado, trabajo, cambio, antes, despues) VALUES (?, ?, ?, ?, ?, ?)')
    .bind(recibido, id, nombre(trabajo || antes || { campo: tid }), cambio, a, d));
  if (borrar) {
    if (antes) { anotar('Borrado', nombre(antes), ''); sentencias.push(db.prepare('DELETE FROM agenda WHERE id = ?').bind(tid)); }
  } else {
    if (!antes) anotar('Creado', '', `${trabajo.inicio}${trabajo.ha ? ' · ' + trabajo.ha + ' ha' : ''}`);
    else for (const k of Object.keys(NOMBRES_AGENDA)) {
      const a = textoAgenda(k, antes[k]), d = textoAgenda(k, trabajo[k]);
      if (a !== d) anotar(NOMBRES_AGENDA[k], a, d);
    }
    sentencias.push(db.prepare('INSERT OR REPLACE INTO agenda (id, datos, ts) VALUES (?, ?, ?)').bind(trabajo.id, JSON.stringify(trabajo), recibido));
  }
  sentencias.push(db.prepare("UPDATE meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k = 'version'"));
  sentencias.push(db.prepare('INSERT OR REPLACE INTO copias (id, ts, workflow, inputs) VALUES (?, ?, ?, ?)').bind(id, recibido, copia.workflow, JSON.stringify(copia.inputs)));
  await db.batch(sentencias);
  ctx.waitUntil(copiarPendientes(env, db, id));
  return responder(200, { ...(await estadoBase(db)), id });
}

// ---------------------------------------------------------------------------
// GPS al momento (pedido del usuario 29-oct-2026): GET /gps devuelve la ultima
// posicion de las maquinas de la operacion consultando a Wialon SOLO PARA LEER
// (token/login, core/search_items, messages/load_interval, core/logout, y el
// buscador de direcciones gis_geocode para la comuna). Una
// consulta a Wialon cada 2 min como maximo: en ese plazo responde la ultima
// consulta (guardada en D1 si esta, y en la memoria del Worker). Las camionetas
// y el camion no salen (la pagina es publica): solo las maquinas de operacion.json.
// "traslado": en los 15 min antes de su ultima posicion fue a 20 km/h o mas
// (en camion o por camino; trabajando en el campo van mas lento).
// ---------------------------------------------------------------------------
const WIALON = 'https://hst-api.wialon.com/wialon/ajax.html';
const GPS_CADA_MS = 2 * 60 * 1000;
const VELOCIDAD_TRASLADO_KMH = 20, MINUTOS_TRASLADO = 15;
let GPS_MEMORIA = null;

async function wialon(svc, params, sid) {
  const cuerpo = new URLSearchParams({ svc, params: JSON.stringify(params) });
  if (sid) cuerpo.set('sid', sid);
  const r = await fetch(WIALON, { method: 'POST', body: cuerpo });
  const d = await r.json();
  if (d && !Array.isArray(d) && d.error) throw new Error(`Wialon respondio error ${d.error} (${svc})`);
  return d;
}

async function consultarWialon(env) {
  const op = await (await fetch(URL_OPERACION_PUBLICADA, { cf: { cacheTtl: 600 } })).json();
  const maquinas = new Set(Object.keys(op.maquinas || {}));
  const login = await wialon('token/login', { token: env.WIALON_TOKEN });
  const sid = login.eid, uid = login.user && login.user.id;
  try {
    const d = await wialon('core/search_items', { spec: { itemsType: 'avl_unit', propName: 'sys_name', propValueMask: '*', sortType: 'sys_name' },
      force: 1, flags: 0x1 | 0x400, from: 0, to: 0 }, sid);
    const salida = {}, recientes = [], ahora = Date.now() / 1000;
    for (const it of d.items || []) {
      const p = it.pos;
      if (!maquinas.has(it.nm) || !p || !p.t) continue;
      salida[it.nm] = { t: p.t, lat: p.y, lon: p.x, v: p.s || 0, traslado: (p.s || 0) >= VELOCIDAD_TRASLADO_KMH };
      if (ahora - p.t < 60 * 60) recientes.push([it.nm, it.id, p.t]);
    }
    if (recientes.length) {
      const lotes = recientes.map(([, id, t]) => ({ svc: 'messages/load_interval',
        params: { itemId: id, timeFrom: t - MINUTOS_TRASLADO * 60, timeTo: t, flags: 1, flagsMask: 1, loadCount: 500 } }));
      const res = await wialon('core/batch', { params: lotes, flags: 0 }, sid);
      (Array.isArray(res) ? res : []).forEach((x, i) => {
        const vmax = Math.max(0, ...((x && x.messages) || []).map(m => (m.pos && m.pos.s) || 0));
        const g = salida[recientes[i][0]];
        g.vmax = vmax; g.traslado = g.traslado || vmax >= VELOCIDAD_TRASLADO_KMH;
      });
    }
    // Direccion de cada posicion (la pagina saca la comuna), todas en una consulta.
    const nombres = Object.keys(salida);
    if (uid && nombres.length) {
      try {
        const r = await fetch(`https://geocode-maps.wialon.com/${new URL(WIALON).host}/gis_geocode`, { method: 'POST', body: new URLSearchParams({
          coords: JSON.stringify(nombres.map(n => ({ lon: salida[n].lon, lat: salida[n].lat }))), flags: '1255211008', uid: String(uid) }) });
        const dirs = await r.json();
        if (Array.isArray(dirs)) nombres.forEach((n, i) => { if (dirs[i]) salida[n].dir = String(dirs[i]).slice(0, 200); });
      } catch (e) { /* sin direcciones: la pagina muestra los campos cercanos */ }
    }
    return salida;
  } finally {
    await wialon('core/logout', {}, sid).catch(() => {});
  }
}

async function gpsAlMomento(env, soloGuardado) {
  if (!env.WIALON_TOKEN) return responder(200, { ok: false, error: 'falta el secreto WIALON_TOKEN en Cloudflare' });
  const db = env.DB ? await base(env).catch(() => null) : null;
  let ultimo = GPS_MEMORIA;
  if (db) {
    const f = await db.prepare("SELECT v FROM meta WHERE k = 'gps'").first().catch(() => null);
    if (f && f.v) { const x = JSON.parse(f.v); if (!ultimo || x.intento > ultimo.intento) ultimo = x; }
  }
  if (soloGuardado) return responder(200, ultimo ? { ...ultimo, guardado: true } : { ok: false, error: 'sin consulta guardada' });
  if (ultimo && Date.now() - ultimo.intento < GPS_CADA_MS) {
    // Ya se consulto hace menos de 2 min: se responde lo de esa consulta.
    return responder(ultimo.ok ? 200 : 502, { ...ultimo, guardado: true, proxima: ultimo.intento + GPS_CADA_MS });
  }
  const intento = Date.now();
  let r;
  try { r = { ok: true, intento, consultado: Date.now(), maquinas: await consultarWialon(env) }; }
  catch (e) { r = { ...(ultimo && ultimo.ok ? ultimo : {}), ok: false, intento, error: String(e.message || e) }; }
  GPS_MEMORIA = r;
  if (db) await db.prepare("INSERT OR REPLACE INTO meta (k, v) VALUES ('gps', ?)").bind(JSON.stringify(r)).run().catch(() => {});
  return responder(r.ok ? 200 : 502, { ...r, guardado: false, proxima: intento + GPS_CADA_MS });
}

export default {
  async fetch(peticion, env, ctx) {
    const url = new URL(peticion.url);
    if (peticion.method === 'OPTIONS') return new Response(null, { headers: CORS });
    // Lecturas de la base (abiertas, como los datos publicados): version (cada 3 s) y estado completo.
    if (peticion.method === 'GET' && (url.pathname === '/version' || url.pathname === '/estado')) {
      try {
        const db = await base(env);
        if (!db) return responder(200, { ok: true, d1: false });
        if (url.pathname === '/version') {
          const v = await db.prepare("SELECT v FROM meta WHERE k = 'version'").first();
          return responder(200, { ok: true, d1: true, version: Number((v && v.v) || 0) });
        }
        ctx.waitUntil(copiarPendientes(env, db).catch(() => {}));  // reintenta copias a GitHub atrasadas
        const e = await estadoBase(db);
        e.acciones = (await db.prepare('SELECT a.id, a.ts, a.tipo, a.datos, c.ok AS copiado FROM acciones a LEFT JOIN copias c ON c.id = a.id ORDER BY a.ts DESC LIMIT 50').all()).results;
        return responder(200, e);
      } catch (e) { return responder(503, { ok: false, error: 'base de datos: ' + String(e.message || e) }); }
    }
    if (peticion.method === 'GET' && url.pathname === '/gps') {
      // ?guardado=1 (la planilla): solo la ultima consulta, sin preguntar a Wialon.
      try { return await gpsAlMomento(env, url.searchParams.get('guardado') === '1'); } catch (e) { return responder(502, { ok: false, error: String(e.message || e) }); }
    }
    // Correo diario (GitHub): correos de los clientes con la clave secreta CLAVE_CLIENTES.
    if (peticion.method === 'GET' && url.pathname === '/clientes') {
      const dada = (peticion.headers.get('Authorization') || '').replace(/^Bearer\s+/i, '');
      if (!env.CLAVE_CLIENTES) return responder(503, { error: 'falta el secreto CLAVE_CLIENTES en Cloudflare' });
      if (!dada || !mismaClave(dada, env.CLAVE_CLIENTES)) { await new Promise(r => setTimeout(r, 1000)); return responder(403, { error: 'clave' }); }
      const db = await base(env).catch(() => null);
      if (!db) return responder(503, { error: 'falta la base D1 (binding DB) en Cloudflare' });
      return responder(200, { ok: true, clientes: await leerClientes(db) });
    }
    // Prueba a mano (GET /probar?hora=00:30 | 07:30 | 09:00 | planilla): lanza esa tarea al
    // tiro y muestra la respuesta de GitHub. Es inofensivo: la corrida no
    // repite un dia ya procesado y el correo no sale dos veces el mismo dia.
    if (url.pathname === '/probar') {
      const hora = url.searchParams.get('hora') || '';
      // /probar?hora=planilla lanza la revision de la planilla (como el Cron).
      const tarea = hora === 'planilla' ? { workflow: 'planilla.yml', inputs: { origen: 'cron' } } : TAREAS[hora];
      if (!tarea) return new Response(`Horas validas: ${Object.keys(TAREAS).join(', ')}, planilla`, { status: 400 });
      const token = env.GITHUB_TOKEN ? `token cargado (${String(env.GITHUB_TOKEN).length} caracteres)` : 'FALTA el secreto GITHUB_TOKEN';
      try {
        await lanzar(env, tarea);
        return new Response(`OK: GitHub acepto lanzar ${tarea.workflow} (${hora}). ${token}. Hora de Chile ahora: ${horaChile(new Date())}.`);
      } catch (e) {
        return new Response(`ERROR: ${e.message}. ${token}.`, { status: 502 });
      }
    }
    // Planilla de Google (Apps Script, sin Origin de navegador): con el PIN.
    if (peticion.method === 'POST' && url.pathname === '/hoja') {
      const datos = await leerCuerpo(peticion);
      if (!datos) return responder(400, { error: 'JSON invalido' });
      const sinPin = await revisarPin(datos, env);
      if (sinPin) return sinPin;
      try { return await desdeHoja(datos, env, ctx); } catch (e) { return responder(502, { error: String(e.message || e) }); }
    }
    // Guardados desde las paginas: solo desde la pagina publicada y con el PIN.
    if (peticion.method === 'POST' && ['/confirmar', '/planilla', '/operacion', '/agenda', '/conflicto', '/clientes'].includes(url.pathname)) {
      if ((peticion.headers.get('Origin') || '') !== ORIGEN_PAGINA) return responder(403, { error: 'origen' });
      const datos = await leerCuerpo(peticion);
      if (!datos) return responder(400, { error: 'JSON invalido' });
      const sinPin = await revisarPin(datos, env);
      if (sinPin) return sinPin;
      try {
        if (url.pathname === '/confirmar') return await confirmar(datos, env, ctx);
        if (url.pathname === '/operacion') return await guardarOperacion(datos, env, ctx);
        if (url.pathname === '/agenda') return await guardarAgenda(datos, env, ctx);
        if (url.pathname === '/conflicto') return await conflictoRevisado(datos, env);
        if (url.pathname === '/clientes') return await clientesDesdePagina(datos, env, ctx);
        // Boton "Actualizar" de reporte2.html: rearma con la pagina Operacion.
        await lanzar(env, { workflow: 'planilla.yml', inputs: { origen: 'boton' } });
        return responder(200, { ok: true });
      } catch (e) { return responder(502, { error: String(e.message || e) }); }
    }
    return new Response('No encontrado', { status: 404 });
  },

  async scheduled(evento, env) {
    const hora = horaChile(new Date(evento.scheduledTime));
    if (evento.cron === CRON_PLANILLA) return;  // revision de la planilla apagada (26-oct-2026)
    const tarea = TAREAS[hora];
    if (!tarea) {
      console.log(`${hora} de Chile: no corresponde (es el horario del otro cambio de hora).`);
      return;
    }
    try {
      await lanzar(env, tarea);
      console.log(`${hora} de Chile: lanzado ${tarea.workflow}`);
    } catch (e) {
      console.log(`${hora} de Chile: ERROR al lanzar ${tarea.workflow}: ${e.message}`);
      throw e;  // queda como error en los registros de Cloudflare
    }
  },
};
