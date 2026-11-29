"""
recibo_puebla.py
================
Genera el COMPROBANTE DE PAGO (recibo) de Puebla a partir de la plantilla
RECIBO_PUEBLA_PLANTILLA.pdf, con el MISMO QR que lleva el permiso.

Se llama desde generar_pdf() de main_puebla.py, así que funciona igual para
el bot, el panel admin y el panel de clientes (15 días, 30 días y 2x1).

CONSECUTIVOS (Supabase, tabla consecutivos_recibo_puebla):
    - folio_atencion : arranca en 179157  -> primer recibo 179158 (+1 c/u)
    - referencia     : arranca en 13125225087732977204 -> primero ...205 (+1 c/u)
  Se guardan como TEXT porque la referencia (20 dígitos) no cabe en bigint.

SQL (correr una sola vez en Supabase):

    create table if not exists consecutivos_recibo_puebla (
        id         bigint generated always as identity primary key,
        tipo       text not null,
        valor      text not null,
        folio      text,
        created_at timestamptz not null default now(),
        unique (tipo, valor)
    );
    alter table consecutivos_recibo_puebla enable row level security;
"""

import os
import threading
import time
from io import BytesIO
from datetime import datetime
from zoneinfo import ZoneInfo

import fitz
import qrcode

TABLA_CONSECUTIVOS = "consecutivos_recibo_puebla"

# Último valor ya usado en el recibo de muestra. El primer recibo real = semilla + 1
SEMILLAS = {
    "folio_atencion": 179157,
    "referencia": 13125225087732977204,
}

CERTIFICADO = "b9i@pGwN&Y5ez>nFwU5mDtN*^5e<nM%X6g>nL$T.<mH(X8jFx"

# ---- Coordenadas (PyMuPDF, origen arriba-izquierda, página 595x842) ----
FONT = "helv"
SIZE = 6
POS_NOMBRE = (75, 114.9)
POS_CURP = (255, 124.9)
POS_REFERENCIA = (451, 113.9)
POS_FECHA_PAGO = (449, 143.9)
POS_FOLIO_ATENCION = (507, 163.8)
POS_EJERCICIO = (81, 234.9)
POS_CERT_1 = (358, 596)
POS_CERT_2 = (358, 606)
CERT_SIZE = 7

# Tapa el "179157" impreso en la plantilla
RECT_TAPA_FOLIO_ATENCION = (505, 157.5, 531, 166.5)
# Zona del QR de la plantilla (el vectorial mide 524.1-562.9 x 107.0-145.8);
# el QR nuevo trae fondo blanco y lo cubre por completo.
RECT_QR = (522, 105, 565, 148)

_lock = threading.Lock()


def _es_duplicado(exc: Exception) -> bool:
    t = str(exc).lower()
    return "duplicate" in t or "23505" in t or "unique" in t


def _ultimo_valor(supabase, tipo: str) -> int:
    r = (
        supabase.table(TABLA_CONSECUTIVOS)
        .select("valor")
        .eq("tipo", tipo)
        .order("id", desc=True)
        .limit(1)
        .execute()
    )
    if r.data:
        return int(str(r.data[0]["valor"]).strip())
    return SEMILLAS[tipo]


def siguiente_consecutivo(supabase, tipo: str, folio: str = "") -> int:
    """Reserva y regresa el siguiente consecutivo (insert + reintento si hay duplicado)."""
    ultimo_error = None
    with _lock:
        for _ in range(50):
            try:
                candidato = _ultimo_valor(supabase, tipo) + 1
                supabase.table(TABLA_CONSECUTIVOS).insert(
                    {"tipo": tipo, "valor": str(candidato), "folio": folio}
                ).execute()
                return candidato
            except Exception as e:  # duplicado u error transitorio
                ultimo_error = e
                if not _es_duplicado(e):
                    time.sleep(0.2)  # error de red/tabla: espera y reintenta
    raise RuntimeError(f"No se pudo reservar consecutivo {tipo}: {ultimo_error}")


def _qr_pixmap(url: str) -> "fitz.Pixmap":
    qr = qrcode.QRCode(border=1)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return fitz.Pixmap(buf.read())


def generar_recibo_pdf(datos: dict, *, supabase, plantilla: str, output_dir: str,
                       base_url: str, tz: str):
    """
    Crea documentos/<folio>_recibo_puebla.pdf. Regresa la ruta, o None si no se
    pudo (el permiso NO debe fallar por culpa del recibo).
    """
    folio = datos["folio"]
    out = os.path.join(output_dir, f"{folio}_recibo_puebla.pdf")
    try:
        if not os.path.exists(plantilla):
            print(f"[RECIBO PUEBLA] Falta plantilla: {plantilla}")
            return None

        ahora = datetime.now(ZoneInfo(tz))
        fecha_pago = ahora.strftime("%d/%m/%Y %H:%M:%S")
        ejercicio = str(ahora.year)

        folio_atencion = siguiente_consecutivo(supabase, "folio_atencion", folio)
        referencia = siguiente_consecutivo(supabase, "referencia", folio)

        doc = fitz.open(plantilla)
        pg = doc[0]

        # Tapar el folio de atención impreso y escribir el nuevo
        pg.draw_rect(fitz.Rect(*RECT_TAPA_FOLIO_ATENCION), color=None,
                     fill=(1, 1, 1), overlay=True)

        def txt(pos, valor, size=SIZE):
            pg.insert_text(pos, str(valor), fontsize=size, color=(0, 0, 0),
                           fontname=FONT)

        txt(POS_NOMBRE, (datos.get("nombre") or "").upper())
        txt(POS_CURP, (datos.get("curp") or "").upper())
        txt(POS_REFERENCIA, referencia)
        txt(POS_FECHA_PAGO, fecha_pago)
        txt(POS_FOLIO_ATENCION, folio_atencion)
        txt(POS_EJERCICIO, ejercicio)
        txt(POS_CERT_1, CERTIFICADO[:25], CERT_SIZE)
        txt(POS_CERT_2, CERTIFICADO[25:], CERT_SIZE)

        # Mismo QR que el permiso, encimado sobre el QR de la plantilla
        pg.insert_image(fitz.Rect(*RECT_QR),
                        pixmap=_qr_pixmap(f"{base_url}/estado_folio/{folio}"),
                        overlay=True)

        doc.save(out)
        doc.close()
        return out
    except Exception as e:
        print(f"[RECIBO PUEBLA] ERROR {folio}: {e}")
        return None
