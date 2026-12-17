// Recibe los archivos diarios de Wialon que manda GitHub (wialon_drive.py)
// y los guarda en tu Google Drive, en la carpeta "Wialon diario CYH".
// Solo escribe en esa carpeta (la crea si no existe). No lee ni toca nada mas.
//
// 1. Cambia la clave de abajo por una palabra larga que inventes (sin espacios).
//    La misma palabra va en el secret DRIVE_CLAVE de GitHub.
// 2. Implementar > Nueva implementacion > Aplicacion web.
//    Ejecutar como: Yo. Quien tiene acceso: Cualquier usuario.

const CLAVE = 'CAMBIA-ESTA-CLAVE';
const NOMBRE_CARPETA = 'Wialon diario CYH';

function doPost(e) {
  try {
    const datos = JSON.parse(e.postData.contents);
    if (CLAVE === 'CAMBIA-ESTA-CLAVE' || datos.clave !== CLAVE) {
      return responder({ ok: false, error: 'clave' });
    }
    const nombre = String(datos.nombre || '');
    if (!/^wialon_[\w\-]+\.csv$/.test(nombre)) {
      return responder({ ok: false, error: 'nombre' });
    }
    const carpeta = obtenerCarpeta();
    const existentes = carpeta.getFilesByName(nombre);
    if (existentes.hasNext()) {
      existentes.next().setContent(datos.contenido);   // mismo dia: se reemplaza
    } else {
      carpeta.createFile(nombre, datos.contenido, MimeType.CSV);
    }
    return responder({ ok: true, nombre: nombre });
  } catch (err) {
    return responder({ ok: false, error: String(err) });
  }
}

function obtenerCarpeta() {
  const carpetas = DriveApp.getRootFolder().getFoldersByName(NOMBRE_CARPETA);
  return carpetas.hasNext() ? carpetas.next() : DriveApp.getRootFolder().createFolder(NOMBRE_CARPETA);
}

function responder(objeto) {
  return ContentService.createTextOutput(JSON.stringify(objeto))
    .setMimeType(ContentService.MimeType.JSON);
}
