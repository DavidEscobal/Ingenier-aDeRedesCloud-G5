"""Genera el PPT del plan de pruebas de G5 (python-pptx)."""
import sys
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
from pptx.enum.dml import MSO_LINE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

OUT = sys.argv[1]
INK, TEAL, MINT, CORAL = '12263A', '0F7C80', '2EC4B6', 'E76F51'
PANEL, TEXT, MUTED, WHITE, LINE = 'F1F5F7', '1F2933', '5B6770', 'FFFFFF', 'C9D3D9'
HEAD, BODY = 'Cambria', 'Calibri'

prs = Presentation()
prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
BLANK = prs.slide_layouts[6]


def rgb(h):
    return RGBColor.from_string(h)


def bg(slide, color):
    f = slide.background.fill
    f.solid()
    f.fore_color.rgb = rgb(color)


def text(slide, x, y, w, h, runs, size=16, color=TEXT, font=BODY, bold=False, align=PP_ALIGN.LEFT,
         anchor=MSO_ANCHOR.TOP, italic=False, name=None):
    """runs: str | lista de párrafos; cada párrafo str o lista de (texto, {bold,color,size})."""
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    if name:
        tb.name = name
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    for m in ('margin_left', 'margin_right', 'margin_top', 'margin_bottom'):
        setattr(tf, m, 0)
    paras = runs if isinstance(runs, list) else [runs]
    for i, para in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        pieces = para if isinstance(para, list) else [(para, {})]
        for t, o in pieces:
            r = p.add_run()
            r.text = t
            r.font.name = o.get('font', font)
            r.font.size = Pt(o.get('size', size))
            r.font.bold = o.get('bold', bold)
            r.font.italic = o.get('italic', italic)
            r.font.color.rgb = rgb(o.get('color', color))
    return tb


def bullets(slide, x, y, w, h, items, size=15, color=TEXT, space=6, marker='•', mcolor=TEAL):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    for m in ('margin_left', 'margin_right', 'margin_top', 'margin_bottom'):
        setattr(tf, m, 0)
    for i, it in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(space)
        r = p.add_run()
        r.text = marker + '  '
        r.font.name, r.font.size, r.font.bold = BODY, Pt(size), True
        r.font.color.rgb = rgb(mcolor)
        pieces = it if isinstance(it, list) else [(it, {})]
        for t, o in pieces:
            r = p.add_run()
            r.text = t
            r.font.name, r.font.size = BODY, Pt(o.get('size', size))
            r.font.bold = o.get('bold', False)
            r.font.color.rgb = rgb(o.get('color', color))
    return tb


def box(slide, x, y, w, h, fill, line=None, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.06, name=None):
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if name:
        s.name = name
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        s.adjustments[0] = radius
    if fill:
        s.fill.solid()
        s.fill.fore_color.rgb = rgb(fill)
    else:
        s.fill.background()
    if line:
        s.line.color.rgb = rgb(line)
        s.line.width = Pt(1)
    else:
        s.line.fill.background()
    s.shadow.inherit = False
    return s


def badge(slide, x, y, n, d=0.9, fill=TEAL, size=26):
    c = box(slide, x, y, d, d, fill, shape=MSO_SHAPE.OVAL, name='Número de prueba')
    tf = c.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = str(n)
    r.font.name, r.font.size, r.font.bold = HEAD, Pt(size), True
    r.font.color.rgb = rgb(WHITE)
    return c


def header(slide, n, kicker, title):
    badge(slide, 0.6, 0.45, n)
    text(slide, 1.75, 0.42, 10.8, 0.35, kicker.upper(), size=13, color=TEAL, bold=True)
    text(slide, 1.75, 0.76, 11.0, 1.1, title, size=26, color=INK, font=HEAD, bold=True)


def placeholder(slide, x, y, w, h, label, hint):
    s = box(slide, x, y, w, h, 'F7FAFB', line=MINT, name='Espacio para la captura')
    s.line.dash_style = MSO_LINE.DASH
    s.line.width = Pt(1.75)
    tf = s.text_frame
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = 'Pegar aquí la captura'
    r.font.name, r.font.size, r.font.bold = BODY, Pt(16), True
    r.font.color.rgb = rgb(TEAL)
    p2 = tf.add_paragraph()
    p2.alignment = PP_ALIGN.CENTER
    r = p2.add_run()
    r.text = label
    r.font.name, r.font.size = BODY, Pt(14)
    r.font.color.rgb = rgb(MUTED)
    text(slide, x, y + h + 0.12, w, 0.45, [[('Qué debe verse: ', {'bold': True, 'color': INK}), (hint, {})]],
         size=13, color=MUTED)


# ---------------------------------------------------------------- 1. Portada
s = prs.slides.add_slide(BLANK)
bg(s, INK)
for i, (x, y, d) in enumerate(((10.3, 0.7, 2.2), (11.6, 2.4, 1.1), (9.6, 3.2, 0.7))):
    c = box(s, x, y, d, d, TEAL if i != 1 else MINT, shape=MSO_SHAPE.OVAL, name='Decoración')
    c.fill.transparency = 0
text(s, 0.8, 1.6, 9.0, 0.5, 'TEL141 · INGENIERÍA DE REDES CLOUD · 2026-2', size=15, color=MINT, bold=True)
text(s, 0.8, 2.15, 9.5, 1.9, 'Plan de pruebas del orquestador', size=48, color=WHITE, font=HEAD, bold=True)
text(s, 0.8, 3.95, 9.0, 0.6, 'PUCP Private Cloud Orchestrator', size=24, color='CADCE3', font=HEAD)
text(s, 0.8, 5.6, 9.0, 0.5, 'Grupo 5', size=18, color=WHITE, bold=True)
text(s, 0.8, 6.0, 9.0, 0.5, 'Seis pruebas · cada una con su evidencia sobre el sistema desplegado', size=14,
     color='9FB3BC')
s.notes_slide.notes_text_frame.text = ('Presentamos las seis pruebas del plan. Cada una tiene una portada (qué se '
                                       'prueba y qué esperamos) y luego sus evidencias reales.')

# ---------------------------------------------------------------- 2. Feedback del profesor
s = prs.slides.add_slide(BLANK)
bg(s, WHITE)
text(s, 0.6, 0.45, 12, 0.8, 'Lo que nos pidió el profesor y cómo lo cubrimos', size=32, color=INK, font=HEAD,
     bold=True)
cards = [
    ('1', 'Seguridad', '«Un usuario que no tiene permiso intenta usar una función, incluso varias veces»',
     'Prueba 1: atacamos el sistema por el API Gateway y mostramos cómo IAM lo bloquea'),
    ('2', 'Manejo de excepciones', '«Ante un body malformado, el módulo debe responder 4xx, nunca 500»',
     'Prueba 2: 32 solicitudes mal formadas contra todos los módulos'),
    ('3', 'Plan por módulo', '«Mostrar las pruebas de cada módulo y, si están avanzados, acciones más completas»',
     'Prueba 3: pruebas de cada microservicio. Pruebas 4 a 6: acciones de punta a punta'),
]
for i, (n, t, quote, how) in enumerate(cards):
    x = 0.6 + i * 4.1
    box(s, x, 1.65, 3.8, 4.9, PANEL, name='Tarjeta de observación')
    badge(s, x + 0.35, 1.95, n, d=0.75, size=22)
    text(s, x + 1.3, 2.08, 2.4, 0.5, t, size=19, color=INK, bold=True, font=HEAD)
    text(s, x + 0.35, 2.95, 3.1, 1.6, quote, size=15, color=MUTED, italic=True)
    box(s, x + 0.35, 4.6, 3.1, 1.6, WHITE, name='Cómo lo cubrimos')
    text(s, x + 0.55, 4.75, 2.7, 1.35, how, size=14, color=TEAL, bold=True)

# ---------------------------------------------------------------- 3. Mapa de las pruebas
s = prs.slides.add_slide(BLANK)
bg(s, WHITE)
text(s, 0.6, 0.45, 12, 0.8, 'Las seis pruebas del plan', size=32, color=INK, font=HEAD, bold=True)
tests = [
    (1, 'Seguridad: usuario sin permisos', 'Seguridad', 'R1C · R1B'),
    (2, 'Manejo de excepciones', 'Funcional (negativa)', 'R1C'),
    (3, 'Pruebas por módulo', 'Unitaria', 'R1'),
    (4, 'Despliegue completo de un slice', 'Integración', 'R1C · R2 · R3'),
    (5, 'Fallo a mitad del despliegue y borrado', 'Integración', 'R1C · R1B · R2 · R3'),
    (6, 'Conectividad, Internet y SSH', 'Funcional', 'R5'),
]
for i, (n, t, tipo, req) in enumerate(tests):
    col, row = i % 3, i // 3
    x, y = 0.6 + col * 4.1, 1.6 + row * 2.75
    box(s, x, y, 3.8, 2.45, PANEL, name='Tarjeta de prueba')
    badge(s, x + 0.3, y + 0.3, n, d=0.7, size=20, fill=TEAL if n > 2 else CORAL)
    text(s, x + 0.3, y + 1.15, 3.2, 0.75, t, size=17, color=INK, bold=True, font=HEAD)
    text(s, x + 0.3, y + 1.9, 3.3, 0.4, [[('Tipo: ', {'bold': True, 'color': INK}), (tipo + '   ', {}),
                                         ('Req.: ', {'bold': True, 'color': INK}), (req, {})]], size=12, color=MUTED)
text(s, 0.6, 7.0, 12, 0.35, 'En coral: las pruebas que responden directamente al feedback del profesor', size=12,
     color=MUTED, italic=True)


# ---------------------------------------------------------------- portada de cada prueba
def portada(n, kicker, title, objetivo, tipo, justificacion, reqs, esperados):
    s = prs.slides.add_slide(BLANK)
    bg(s, WHITE)
    header(s, n, kicker, title)
    box(s, 0.6, 2.0, 5.9, 5.0, PANEL, name='Panel izquierdo')
    text(s, 0.95, 2.22, 5.3, 0.35, 'OBJETIVO', size=12, color=TEAL, bold=True)
    text(s, 0.95, 2.57, 5.3, 1.3, objetivo, size=16, color=TEXT)
    text(s, 0.95, 3.95, 5.3, 0.35, 'TIPO DE PRUEBA', size=12, color=TEAL, bold=True)
    text(s, 0.95, 4.28, 5.3, 0.7, tipo, size=16, color=INK, bold=True)
    text(s, 0.95, 5.05, 5.3, 0.35, 'POR QUÉ ES IMPORTANTE', size=12, color=TEAL, bold=True)
    text(s, 0.95, 5.38, 5.3, 1.55, justificacion, size=14, color=TEXT)
    box(s, 6.8, 2.0, 5.95, 5.0, WHITE, line=LINE, name='Panel derecho')
    text(s, 7.15, 2.22, 5.4, 0.35, 'REQUERIMIENTOS QUE VALIDA', size=12, color=TEAL, bold=True)
    bullets(s, 7.15, 2.6, 5.35, 1.35, reqs, size=14)
    text(s, 7.15, 3.95, 5.4, 0.35, 'RESULTADOS ESPERADOS', size=12, color=TEAL, bold=True)
    bullets(s, 7.15, 4.33, 5.35, 2.6, esperados, size=14, marker='✓', mcolor=MINT)
    return s


def evidencia(n, kicker, title, slots, notas):
    s = prs.slides.add_slide(BLANK)
    bg(s, WHITE)
    header(s, n, kicker, title)
    if len(slots) == 1:
        placeholder(s, 0.6, 2.0, 12.13, 4.5, *slots[0])
    else:
        for i, sl in enumerate(slots):
            placeholder(s, 0.6 + i * 6.2, 2.0, 5.93, 4.5, *sl)
    s.notes_slide.notes_text_frame.text = notas
    return s


# ---- Prueba 1
portada(1, 'Prueba 1 · Seguridad', '¿Qué pasa si alguien intenta usar lo que no le corresponde?',
        'Comprobar que el sistema bloquea a un usuario que intenta hacer algo sin permiso, aunque insista o '
        'falsifique su identidad.',
        'Seguridad · ataques al sistema desplegado',
        'Profesores y alumnos comparten la misma nube. Si alguien pudiera borrar slices ajenos o darse permisos de '
        'administrador, nadie podría confiar en el sistema. Toda solicitud entra por el API Gateway, que consulta '
        'al módulo IAM antes de dejarla pasar.',
        [[('R1C: ', {'bold': True}), ('validar que el usuario esté autenticado y tenga permiso', {})],
         [('R1B: ', {'bold': True}), ('varios usuarios a la vez, cada uno con lo suyo', {})]],
        [[('Sin credenciales o con credenciales falsas → ', {}), ('401', {'bold': True})],
         [('Usuario sin permiso (alumno o profesor) → ', {}), ('403', {'bold': True})],
         [('Recurso de otro usuario → ', {}), ('404', {'bold': True}), (' (ni siquiera se revela)', {})],
         [('Contraseña incorrecta repetida → ', {}), ('bloqueo 429', {'bold': True}),
          (' por 60 s, registrado en la auditoría', {})]])
CMD1 = 'ssh -t g5-app "cd ~/g5-app/scripts && python3 pruebas_seguridad.py --salida ../evidencias/seguridad.txt"'
evidencia(1, 'Prueba 1 · Evidencia', 'Credenciales ausentes, falsas o vencidas',
          [('Salida del script: secciones SEC-1, SEC-2 y SEC-3',
            'requests sin token, token inventado, firma alterada, token «alg: none» y token usado tras el logout: todos 401')],
          'Comando: ' + CMD1)
evidencia(1, 'Prueba 1 · Evidencia', 'Escalada de privilegios y recursos de otros usuarios',
          [('SEC-4: el alumno intenta crear un admin o cambiarse de rol',
            'todas las acciones de administrador devuelven 403'),
           ('SEC-5 y SEC-6: borradores y slices ajenos, microservicios internos',
            '403/404 para recursos ajenos; los módulos internos exigen credenciales')],
          'Mismo comando que la lámina anterior (una sola ejecución). ' + CMD1)
evidencia(1, 'Prueba 1 · Evidencia', 'Un atacante insiste: fuerza bruta en el login',
          [('SEC-7: 8 intentos seguidos con contraseña incorrecta',
            'del 1 al 5 → 401; desde el 6.º → 429 con Retry-After; la auditoría de IAM muestra «rate_limited»')],
          'Mismo comando. Ver también: ssh g5-app "cat ~/g5-app/evidencias/seguridad.txt"')

# ---- Prueba 2
portada(2, 'Prueba 2 · Manejo de excepciones', '¿Qué pasa si alguien envía una solicitud mal formada?',
        'Comprobar que cada módulo detecta los datos incorrectos y responde con un error claro (4xx), en vez de '
        'caerse con un error interno (500).',
        'Funcional · pruebas negativas (robustez)',
        'Un 500 significa que una excepción quedó sin manejar: el usuario no sabe qué corregir y pueden quedar '
        'recursos a medias. Estas pruebas se ejecutan en cada cambio del código, para detectar el error antes de '
        'desplegarlo.',
        [[('R1C: ', {'bold': True}), ('validar que el body tenga la sintaxis correcta', {})],
         [('R1C: ', {'bold': True}), ('lidiar con errores', {})]],
        ['32 solicitudes inválidas: JSON roto, tipos incorrectos, campos que faltan o sobran, cuerpo de 3 MB, '
         'IDs inexistentes, métodos no permitidos',
         [('Todas responden ', {}), ('4xx con un mensaje', {'bold': True}), (' que indica qué corregir', {})],
         [('Ninguna respuesta 500', {'bold': True})],
         'No se crea ningún slice ni borrador con datos inválidos'])

s = prs.slides.add_slide(BLANK)
bg(s, WHITE)
header(s, 2, 'Prueba 2 · Hallazgo', 'Las pruebas encontraron dos excepciones mal manejadas')
for i, (caso, antes, causa, despues) in enumerate((
        ('Proveedor inexistente («aws»)', '503 · «servicio no disponible»',
         'El slice-manager no validaba el proveedor y le preguntaba al monitoreo por «aws»',
         '422 · «proveedor no admitido»'),
        ('Cuerpo de 3 MB', '503 · «servicio no disponible»',
         'Nadie frenaba el cuerpo gigante: llegaba al platform-manager, que cortaba la conexión',
         '413 · «cuerpo demasiado grande» (el gateway lo frena en la entrada)'))):
    y = 1.85 + i * 2.55
    box(s, 0.6, y, 12.13, 2.25, PANEL, name='Hallazgo')
    text(s, 0.95, y + 0.25, 3.4, 0.9, caso, size=18, color=INK, bold=True, font=HEAD)
    text(s, 0.95, y + 1.15, 3.4, 0.9, causa, size=13, color=MUTED)
    box(s, 4.6, y + 0.45, 3.4, 1.35, WHITE, line=CORAL, name='Antes')
    text(s, 4.8, y + 0.6, 3.0, 0.3, 'ANTES', size=12, color=CORAL, bold=True)
    text(s, 4.8, y + 0.95, 3.0, 0.75, antes, size=16, color=INK, bold=True)
    arr = s.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(8.2), Inches(y + 0.92), Inches(0.6), Inches(0.42))
    arr.fill.solid()
    arr.fill.fore_color.rgb = rgb(MINT)
    arr.line.fill.background()
    box(s, 9.0, y + 0.45, 3.45, 1.35, WHITE, line=MINT, name='Después')
    text(s, 9.2, y + 0.6, 3.1, 0.3, 'DESPUÉS DE CORREGIR', size=12, color=TEAL, bold=True)
    text(s, 9.2, y + 0.95, 3.1, 0.75, despues, size=15, color=INK, bold=True)
text(s, 0.6, 7.0, 12.1, 0.35, 'Cada corrección quedó con su prueba automática, para que el error no vuelva a '
     'aparecer.', size=13, color=MUTED, italic=True)
CMD2 = 'ssh -t g5-app "cd ~/g5-app/scripts && python3 pruebas_excepciones.py --salida ../evidencias/excepciones.txt"'
evidencia(2, 'Prueba 2 · Evidencia', 'Antes y después de corregir',
          [('Primera ejecución: 31/34 PASS', 'los dos casos en FAIL (EXC-14 y EXC-16) con 503'),
           ('Después de corregir: 34/34 PASS', 'EXC-14 → 422, EXC-16 → 413 y «0 respuestas 5xx»')],
          'Antes: ssh g5-app "cat ~/g5-app/evidencias/excepciones_antes_de_corregir.txt"\nDespués: ' + CMD2)
evidencia(2, 'Prueba 2 · Evidencia', 'Mensajes claros y nada creado',
          [('Detalle de las filas: cada error indica el campo o el motivo',
            'p. ej. «body.owner: Extra inputs are not permitted», «header.Idempotency-Key: Field required»; '
            'y la verificación final: slices y borradores sin cambios')],
          'Misma ejecución del comando anterior: ' + CMD2)

# ---- Prueba 3
portada(3, 'Prueba 3 · Pruebas por módulo', '¿Cada módulo funciona por separado?',
        'Verificar cada microservicio de forma aislada con pruebas automáticas, antes de probarlos juntos.',
        'Unitaria (por módulo)',
        'Si un módulo falla, se detecta en su propia prueba y no durante una demo. Las 217 pruebas se ejecutan '
        'con un solo comando antes de cada subida al repositorio.',
        [[('R1: ', {'bold': True}), ('un módulo por función: persistencia, red entre módulos, colas y logs', {})]],
        [[('217 pruebas automáticas en verde', {'bold': True})],
         '146 del núcleo y los drivers · 71 de los microservicios',
         'Contratos de las APIs al día',
         'Sin secretos en el código'])

s = prs.slides.add_slide(BLANK)
bg(s, WHITE)
header(s, 3, 'Prueba 3 · Qué cubre cada módulo', 'Pruebas automáticas por módulo')
mods = [('Platform manager (motor, reservas, driver Linux, agente)', 102),
        ('Driver de OpenStack', 38), ('Slice Manager', 26), ('VM Placement', 22), ('Topology Manager', 9),
        ('API Gateway', 8), ('IAM', 7), ('Monitoreo', 3), ('Image Catalog', 2)]
cd = CategoryChartData()
cd.categories = [m for m, _ in reversed(mods)]
cd.add_series('Pruebas', [v for _, v in reversed(mods)])
gf = s.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, Inches(0.6), Inches(1.7), Inches(8.2), Inches(5.3), cd)
ch = gf.chart
ch.has_legend = False
ch.has_title = False
ch.plots[0].gap_width = 45
ch.plots[0].has_data_labels = True
dl = ch.plots[0].data_labels
dl.font.size, dl.font.bold, dl.font.name = Pt(12), True, BODY
dl.font.color.rgb = rgb(INK)
dl.position = XL_LABEL_POSITION.OUTSIDE_END
ser = ch.series[0]
ser.format.fill.solid()
ser.format.fill.fore_color.rgb = rgb(TEAL)
ch.value_axis.visible = False
ch.value_axis.has_major_gridlines = False
ca = ch.category_axis
ca.tick_labels.font.size, ca.tick_labels.font.name = Pt(12), BODY
ca.tick_labels.font.color.rgb = rgb(TEXT)
ca.format.line.color.rgb = rgb(LINE)
box(s, 9.2, 1.9, 3.55, 2.2, INK, name='Total')
text(s, 9.45, 2.05, 3.1, 1.0, '217', size=54, color=WHITE, font=HEAD, bold=True)
text(s, 9.45, 3.15, 3.1, 0.8, 'pruebas automáticas, todas en verde', size=15, color='CADCE3')
box(s, 9.2, 4.35, 3.55, 2.45, PANEL, name='Ejemplos')
text(s, 9.45, 4.5, 3.1, 0.35, 'EJEMPLOS', size=12, color=TEAL, bold=True)
bullets(s, 9.45, 4.85, 3.15, 1.9, ['IAM: tokens, roles, bloqueo por intentos', 'Placement: elige servidor o rechaza',
                                   'Drivers: crean y borran en orden'], size=13, space=4)
evidencia(3, 'Prueba 3 · Evidencia', 'Las pruebas de todos los módulos en verde',
          [('Salida de scripts/verificar.sh',
            '«Ran 146 tests … OK», «Ran 71 tests … OK», contratos OpenAPI al día y sin secretos: «TODO OK»')],
          'Comando (en la PC con el entorno de pruebas): bash scripts/verificar.sh — lo ejecuta Claude y pasa la salida.')

# ---- Prueba 4
portada(4, 'Prueba 4 · Integración', '¿Se puede crear un slice completo, de principio a fin?',
        'Que un slice pedido desde la web se despliegue completo: se reservan recursos, se crean las redes y las '
        'VMs en orden, y el slice queda listo (READY).',
        'Integración',
        'Es el flujo principal del orquestador. Participan la web, el gateway, IAM, el Slice Manager, el VM '
        'Placement, el Platform Manager y los drivers de Linux y OpenStack.',
        [[('R1C: ', {'bold': True}), ('crear los elementos en el orden correcto', {})],
         [('R2: ', {'bold': True}), ('VMs y enlaces en los servidores Linux', {})],
         [('R3: ', {'bold': True}), ('VMs en OpenStack, cada slice visible en Horizon', {})]],
        ['Eventos en orden: PREPARED → NETWORK_READY → READY',
         'Cada VM en el servidor que decidió el placement',
         'En OpenStack: un proyecto por slice, visible en Horizon',
         'Procesos QEMU de las VMs en los servidores'])
evidencia(4, 'Prueba 4 · Evidencia', 'El slice se crea desde la web y queda READY',
          [('Web: formulario de la topología y el slice en estado READY',
            'el detalle del slice con los eventos PREPARED → NETWORK_READY → READY y el servidor de cada VM')],
          'Desde la web (Mis slices → nuevo). Alternativa por consola: ssh -t g5-app "cd ~/g5-app && python3 '
          'scripts/smoke_gateway_slices.py --user admin123 --template templates/os-lineal-1g.json --provider openstack --keep"')
evidencia(4, 'Prueba 4 · Evidencia', 'Las VMs existen donde se decidió',
          [('Horizon: el proyecto del slice y sus instancias', 'cada VM con su compute (worker) y estado Activo'),
           ('Procesos QEMU de las VMs', 'qemu-system-x86_64 de cada VM en el servidor que indicó el placement')],
          'Horizon por el túnel del laboratorio. QEMU (Linux): ssh g5-s1 "ps -eo args | grep qemu-system | grep -v grep"')

# ---- Prueba 5
portada(5, 'Prueba 5 · Integración', '¿Qué pasa si algo falla a mitad del despliegue, y al borrar un slice?',
        'Que un despliegue fallido no deje recursos a medias, y que borrar un slice libere todo lo que usaba.',
        'Integración',
        'Los recursos sin dueño consumen capacidad hasta agotar los servidores. Si un paso falla, el Slice '
        'Manager reintenta y, si no puede, deshace lo que alcanzó a crear (compensación).',
        [[('R1C: ', {'bold': True}), ('lidiar con errores y conflictos de recursos', {})],
         [('R1B y R3: ', {'bold': True}), ('borrar slices', {})],
         [('R2: ', {'bold': True}), ('borrar las imágenes que ya no se usan', {})]],
        ['Despliegue fallido → estado FAILED_CLEANED, sin VMs, redes ni reservas',
         'Borrado → DELETED en segundos',
         'Servidores limpios: sin procesos QEMU, bridges ni namespaces del slice',
         'Reservas de CPU, RAM y disco liberadas'])
evidencia(5, 'Prueba 5 · Evidencia', 'Un despliegue que falla se deshace solo',
          [('Eventos del slice fallido: reintentos y compensación', 'estado final FAILED_CLEANED'),
           ('Monitoreo o servidores después del fallo', 'ninguna VM ni reserva quedó del intento fallido')],
          'Comandos en la guía de evidencias (los pasa Claude).')
evidencia(5, 'Prueba 5 · Evidencia', 'Borrar un slice libera todo',
          [('El slice pasa a DELETED', 'salida del borrado o la web, con el tiempo que tardó'),
           ('Servidores sin restos', 'sin procesos QEMU ni bridges del slice; el monitoreo muestra las reservas en 0')],
          'Borrado: ssh -t g5-app "cd ~/g5-app && python3 scripts/smoke_gateway_slices.py --user admin123 '
          '--delete <slice_id>"')

# ---- Prueba 6
portada(6, 'Prueba 6 · Funcional', '¿Las VMs se comunican y salen a Internet?',
        'Que las VMs de un mismo enlace se comuniquen aunque estén en servidores distintos, y que solo las VMs '
        'marcadas con Internet salgan y acepten SSH.',
        'Funcional',
        'Un slice solo sirve si sus VMs se comunican entre sí. La salida a Internet y el acceso por SSH deben '
        'limitarse a las VMs que lo pidieron.',
        [[('R5: ', {'bold': True}), ('salida a Internet y reglas de seguridad', {})],
         [('R5: ', {'bold': True}), ('acceso desde Internet (SSH) a las VMs que lo requieran', {})],
         [('R2 y R3: ', {'bold': True}), ('cada enlace es una red VLAN separada', {})]],
        ['Ping entre VMs de un enlace en servidores distintos: 0 % de pérdida',
         'VM con Internet: responde ping a 8.8.8.8',
         'VM sin Internet: no tiene salida',
         'SSH a la VM con acceso público'])
evidencia(6, 'Prueba 6 · Evidencia', 'Las VMs de un enlace se comunican',
          [('Ping entre dos VMs del mismo enlace en servidores distintos',
            '«3 packets transmitted, 3 received, 0% packet loss» y en qué servidor está cada VM')],
          'Consola VNC de la VM (web). Comando en la VM: ping -c3 <IP de la otra VM>')
evidencia(6, 'Prueba 6 · Evidencia', 'Solo las VMs autorizadas salen a Internet',
          [('Ping a 8.8.8.8 desde la VM con Internet, y fallo desde una sin Internet',
            'la VM con Internet responde; la otra no tiene ruta'),
           ('SSH a la VM con acceso público', 'inicio de sesión exitoso en la VM')],
          'En la VM: ping -c3 8.8.8.8. SSH: ssh -J g5-gw alumno@<IP pública de la VM>')

# ---------------------------------------------------------------- Cierre
s = prs.slides.add_slide(BLANK)
bg(s, INK)
text(s, 0.8, 0.6, 11.5, 0.9, 'Lo que nos dejaron las pruebas', size=36, color=WHITE, font=HEAD, bold=True)
cols = [('Encontramos y corregimos', MINT,
         ['Proveedor inexistente: de 503 a 422', 'Cuerpo gigante: de 503 a 413, frenado en el gateway',
          'Cada corrección con su prueba automática']),
        ('Lo que el sistema ya garantiza', MINT,
         ['Nadie usa funciones sin permiso: 401, 403 y bloqueo por intentos',
          'Los errores de entrada se responden con 4xx y un mensaje', 'Un fallo no deja recursos a medias']),
        ('Lo que sigue', CORAL,
         ['Editar slices ya desplegados (aún no implementado)',
          'VM que hace de switch entre servidores: depende del switch del laboratorio (en consulta con el JP)',
          'SSH directo: falta la ruta de la VPN'])]
for i, (t, c, items) in enumerate(cols):
    x = 0.8 + i * 4.0
    box(s, x, 1.85, 3.7, 3.9, '1B3550', name='Columna de cierre')
    text(s, x + 0.3, 2.1, 3.1, 0.8, t, size=19, color=c, bold=True, font=HEAD)
    bullets(s, x + 0.3, 3.0, 3.15, 3.6, items, size=14, color='E6EEF2', mcolor=c, space=10)

prs.save(OUT)
print('ok', len(prs.slides))
