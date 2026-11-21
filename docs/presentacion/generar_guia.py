"""Genera la guía de exposición del plan de pruebas (Word) con python-docx."""
import sys
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor, Cm

OUT = sys.argv[1]
TEAL, INK, MUTED = RGBColor(0x0F, 0x7C, 0x80), RGBColor(0x12, 0x26, 0x3A), RGBColor(0x5B, 0x67, 0x70)

doc = Document()
for s in doc.sections:
    s.left_margin = s.right_margin = Cm(2.2)
    s.top_margin = s.bottom_margin = Cm(2.0)
st = doc.styles
st['Normal'].font.name = 'Calibri'
st['Normal'].font.size = Pt(11)
st['Normal'].paragraph_format.space_after = Pt(6)
for name, size, color in (('Title', 26, INK), ('Heading 1', 18, INK), ('Heading 2', 14, TEAL), ('Heading 3', 12, INK)):
    f = st[name].font
    f.name, f.size, f.color.rgb, f.bold = 'Cambria', Pt(size), color, True
    rpr = st[name].element.get_or_add_rPr()
    fonts = rpr.find(qn('w:rFonts'))
    if fonts is None:
        fonts = OxmlElement('w:rFonts')
        rpr.append(fonts)
    for a in ('w:ascii', 'w:hAnsi', 'w:cs', 'w:eastAsia'):
        fonts.set(qn(a), 'Cambria')
    st[name].paragraph_format.space_before = Pt(14 if name != 'Title' else 0)
    st[name].paragraph_format.space_after = Pt(6)
    st[name].paragraph_format.keep_with_next = True


def p(text, bold_prefix=None, italic=False, color=None, size=None):
    para = doc.add_paragraph()
    if bold_prefix:
        r = para.add_run(bold_prefix)
        r.bold = True
    r = para.add_run(text)
    r.italic = italic
    if color:
        r.font.color.rgb = color
    if size:
        r.font.size = Pt(size)
    return para


def bullets(items, style='List Bullet'):
    for it in items:
        para = doc.add_paragraph(style=style)
        if isinstance(it, tuple):
            r = para.add_run(it[0])
            r.bold = True
            para.add_run(it[1])
        else:
            para.add_run(it)


def decir(text):
    """Frase sugerida para decir en la exposición (cita destacada)."""
    para = doc.add_paragraph()
    para.paragraph_format.left_indent = Cm(0.8)
    pPr = para._p.get_or_add_pPr()
    shd = OxmlElement('w:shd')
    shd.set(qn('w:val'), 'clear')
    shd.set(qn('w:color'), 'auto')
    shd.set(qn('w:fill'), 'E8F4F4')
    pPr.append(shd)
    r = para.add_run('Para decir: ')
    r.bold = True
    r.font.color.rgb = TEAL
    r2 = para.add_run(text)
    r2.italic = True


def cmd(text):
    para = doc.add_paragraph()
    para.paragraph_format.left_indent = Cm(0.8)
    r = para.add_run(text)
    r.font.name = 'Consolas'
    r.font.size = Pt(9.5)
    r._element.rPr.rFonts.set(qn('w:eastAsia'), 'Consolas')


def tabla(cab, filas, anchos):
    t = doc.add_table(rows=1, cols=len(cab))
    t.style = 'Light Grid Accent 1'
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(cab):
        c = t.rows[0].cells[i]
        c.text = ''
        r = c.paragraphs[0].add_run(h)
        r.bold = True
    for f in filas:
        cells = t.add_row().cells
        for i, v in enumerate(f):
            cells[i].text = v
    for row in t.rows:
        for i, w in enumerate(anchos):
            row.cells[i].width = Cm(w)
    doc.add_paragraph()


# ------------------------------------------------------------------ portada
doc.add_paragraph('Guía de exposición', style='Title')
p('Plan de pruebas del orquestador · PUCP Private Cloud Orchestrator', size=14, color=MUTED)
p('Grupo 5 · TEL141 Ingeniería de Redes Cloud · 2026-2', color=MUTED)
p('Esta guía acompaña al PPT «Plan_de_Pruebas_G5.pptx». Explica, lámina por lámina, qué se muestra, qué decir, '
  'qué comandos se usaron para obtener cada evidencia y cómo responder las preguntas más probables.')

doc.add_heading('1. Idea general de la exposición', level=1)
p('El plan tiene seis pruebas. Cada una se presenta con una portada (objetivo, tipo de prueba, por qué es '
  'importante, requerimientos y resultados esperados) y luego sus evidencias reales, tomadas del sistema desplegado.')
tabla(['N.º', 'Prueba', 'Tipo', 'Requerimientos'], [
    ['1', 'Seguridad: un usuario intenta usar lo que no le corresponde', 'Seguridad', 'R1C, R1B'],
    ['2', 'Manejo de excepciones: solicitudes mal formadas', 'Funcional (negativa)', 'R1C'],
    ['3', 'Pruebas por módulo', 'Unitaria', 'R1'],
    ['4', 'Despliegue completo de un slice', 'Integración', 'R1C, R2, R3'],
    ['5', 'Fallo a mitad del despliegue y borrado', 'Integración', 'R1C, R1B, R2, R3'],
    ['6', 'Conectividad, Internet y SSH', 'Funcional', 'R5'],
], [1.2, 8.0, 3.4, 3.4])

doc.add_heading('2. Lo que pidió el profesor y cómo lo cubrimos', level=1)
p('En exposiciones anteriores el profesor hizo tres observaciones. El plan responde a cada una:')
bullets([
    ('Seguridad: ', 'mostrar con evidencias qué hace el sistema cuando un usuario sin permiso intenta usar una '
                    'función, incluso varias veces. → Prueba 1.'),
    ('Manejo de excepciones: ', 'ante un body malformado, el módulo debe responder 4xx y nunca 500. → Prueba 2.'),
    ('Plan por módulo: ', 'mostrar las pruebas de cada módulo y, si están avanzados, acciones más completas. '
                          '→ Prueba 3 (módulos) y Pruebas 4 a 6 (acciones de punta a punta).'),
])
p('Además, el requerimiento R1C del enunciado pide exactamente lo mismo: «validar que el usuario esté autenticado y '
  'tenga autorización» y «validar que el body de las solicitudes tenga la sintaxis correcta».')

doc.add_heading('Conceptos que conviene tener claros', level=2)
tabla(['Código', 'Significa', 'Ejemplo en nuestro sistema'], [
    ['401', 'No autenticado: sin credencial o credencial falsa/vencida', 'Request sin token, token inventado'],
    ['403', 'Autenticado, pero sin permiso', 'Un alumno intenta crear un usuario admin'],
    ['404', 'No existe (o no se revela que existe)', 'Slice de otro usuario, ID inexistente'],
    ['409', 'Conflicto con el estado del sistema', 'No hay disco para el slice, usuario duplicado'],
    ['413', 'Cuerpo demasiado grande', 'Solicitud de 3 MB'],
    ['422', 'Datos inválidos (sintaxis o tipos)', 'JSON roto, vcpus = "dos", campo extra'],
    ['429', 'Demasiados intentos', 'Sexto login fallido en 60 s'],
    ['500', 'Excepción no manejada (error del servidor)', 'Lo que nunca debe pasar ante un error del cliente'],
    ['502/503/504', 'Falló otro servicio del que se depende', 'IAM o un módulo interno caído'],
], [2.2, 6.6, 7.2])
p('Regla para recordar: 4xx = el error es del cliente y el sistema lo detectó. 5xx = el error es del servidor.')

# ------------------------------------------------------------------ prueba 1
doc.add_heading('3. Prueba 1 · Seguridad', level=1)
p('«¿Qué pasa si alguien intenta usar lo que no le corresponde?»', italic=True, color=TEAL)
doc.add_heading('Qué se prueba', level=2)
p('Que el sistema bloquea a un usuario que intenta hacer algo sin permiso, aunque insista o falsifique su identidad. '
  'Toda solicitud entra por el API Gateway, que consulta al módulo IAM antes de dejarla pasar a los demás módulos.')
doc.add_heading('Cómo se obtuvo la evidencia', level=2)
p('Con el script pruebas_seguridad.py, que ataca el sistema desplegado por el gateway. No crea VMs. Usa usuarios de '
  'prueba: prof1 y prof2 (profesores) y alumno1 (alumno).')
cmd('ssh -t g5-app "cd ~/g5-app/scripts && python3 pruebas_seguridad.py --salida ../evidencias/seguridad.txt"')
p('Resultado obtenido: 36/36 PASS.', bold_prefix='')
doc.add_heading('Qué muestra cada grupo de ataques', level=2)
tabla(['Grupo', 'Ataque', 'Respuesta'], [
    ['SEC-1', 'Requests sin token (listar slices, crear slice, listar usuarios)', '401'],
    ['SEC-2', 'Token inventado, firma alterada, token sin firma («alg: none») con rol admin', '401'],
    ['SEC-3', 'Token reutilizado después de cerrar sesión', '401'],
    ['SEC-4', 'Alumno: crear admin, cambiarse de rol, crear slice, leer auditoría. Profesor: crear admin, '
              'curso ajeno, importar imagen', '403'],
    ['SEC-5', 'Leer, modificar o borrar borradores y slices de otro usuario; consola ajena', '404'],
    ['SEC-6', 'Llamar directo a los microservicios internos, saltándose el gateway', '401'],
    ['SEC-7', 'Fuerza bruta: 8 logins con contraseña incorrecta', '401 ×5, luego 429; la contraseña '
                                                                    'correcta también queda bloqueada'],
], [1.6, 10.4, 4.0])
decir('Probamos el sistema como lo haría un atacante. Sin credenciales o con credenciales falsas recibe 401; con una '
      'cuenta sin permisos, 403; si intenta tocar recursos de otro usuario, 404, porque el sistema ni siquiera revela '
      'que existen. Y si insiste con la contraseña, a partir del sexto intento queda bloqueado 60 segundos, y eso '
      'queda registrado en la auditoría de IAM.')
doc.add_heading('Detalles para explicar', level=2)
bullets([
    ('¿Por qué 404 y no 403 para recursos ajenos? ', 'Con 403 el atacante sabría que el recurso existe. Con 404 no '
                                                     'obtiene ninguna información.'),
    ('SEC-6: ', 'los microservicios internos no están publicados fuera del app server; solo el gateway (8000) y la '
                'web (8080), y solo en 127.0.0.1. Aun dentro de la red interna, exigen credenciales.'),
    ('SEC-7: ', 'el bloqueo cuenta los intentos por usuario en una ventana de 60 s. El script espera 61 s antes de '
                'empezar para que el conteo arranque en cero.'),
])

# ------------------------------------------------------------------ prueba 2
doc.add_heading('4. Prueba 2 · Manejo de excepciones', level=1)
p('«¿Qué pasa si alguien envía una solicitud mal formada?»', italic=True, color=TEAL)
doc.add_heading('Qué se prueba', level=2)
p('Que cada módulo detecta los datos incorrectos y responde con un error claro (4xx), en vez de caerse con un error '
  'interno (500). Un 500 significa que una excepción quedó sin manejar: el usuario no sabe qué corregir y pueden '
  'quedar recursos a medias. Estas pruebas sirven en todo el flujo de desarrollo: se ejecutan en cada cambio del '
  'código para detectar el error antes de desplegarlo.')
doc.add_heading('Cómo se obtuvo la evidencia', level=2)
p('Con el script pruebas_excepciones.py: 32 solicitudes inválidas a login, slices, topologías, borradores, IAM, '
  'monitoreo e imágenes. Al final verifica que no hubo ningún 5xx y que no se creó nada.')
cmd('ssh -t g5-app "cd ~/g5-app/scripts && python3 pruebas_excepciones.py --salida ../evidencias/excepciones.txt"')
doc.add_heading('El hallazgo: las pruebas encontraron dos excepciones mal manejadas', level=2)
tabla(['Caso', 'Antes', 'Causa', 'Después de corregir'], [
    ['Proveedor inexistente («aws»)', '503 «servicio no disponible»',
     'El slice-manager no validaba el proveedor y el error del monitoreo se leía como servicio caído',
     '422 «proveedor no admitido»'],
    ['Cuerpo de 3 MB', '503 «servicio no disponible»',
     'Nadie frenaba el cuerpo gigante; llegaba al platform-manager, que cortaba la conexión',
     '413 «cuerpo demasiado grande»: el gateway lo frena en la entrada'],
], [3.4, 3.0, 5.8, 3.8])
p('Primera ejecución: 31/34 PASS (los dos casos en FAIL). Después de corregir y desplegar: 34/34 PASS. Cada '
  'corrección quedó con su prueba automática para que el error no vuelva.')
decir('Este script no está hecho para dar todo en verde. La primera vez dio 31 de 34: encontró dos casos donde el '
      'sistema respondía 503 en vez de 4xx. Corregimos el código, volvimos a ejecutar y ahora da 34 de 34. Para eso '
      'sirven estas pruebas: encuentran excepciones mal manejadas antes de que lleguen al usuario.')
doc.add_heading('Verificación a mano, sin el script', level=2)
p('Para mostrar que el resultado no está escrito de antemano, se repitieron casos con curl dentro del app server:')
tabla(['Comando (resumen)', 'Qué envía', 'Respuesta'], [
    ['Login con -d \'{"username": "admin\'', 'JSON cortado a la mitad', '422 «JSON decode error»'],
    ['Crear slice con "owner": "admin"', 'Campo que no existe en la API', '422 «Extra inputs are not permitted»'],
    ['Crear slice con "provider": "aws"', 'Plataforma no soportada (caso corregido)', '422 «Proveedor no soportado»'],
    ['Enviar /tmp/grande.json (3 MB)', 'Cuerpo gigante (caso corregido)', '413 «Cuerpo demasiado grande»'],
    ['GET /v1/slices/ffff…', 'Slice inexistente', '404 «not_found»'],
], [5.4, 5.4, 5.2])

# ------------------------------------------------------------------ prueba 3
doc.add_heading('5. Prueba 3 · Pruebas por módulo', level=1)
p('«¿Cada módulo funciona por separado?»', italic=True, color=TEAL)
p('Cada microservicio tiene sus pruebas automáticas, que lo verifican de forma aislada antes de probarlos juntos. '
  'En total son 217 pruebas, todas en verde: 146 del núcleo y los drivers, y 71 de los microservicios. Se ejecutan con '
  'un solo comando (scripts/verificar.sh) antes de cada subida al repositorio.')
tabla(['Módulo', 'Pruebas', 'Ejemplos de lo que comprueban'], [
    ['Platform Manager (motor, reservas, driver Linux, agente)', '102', 'Orden de creación, reintentos, compensación'],
    ['Driver de OpenStack', '38', 'Keystone, Nova, Neutron, Glance; errores de Nova compensados'],
    ['Slice Manager', '26', 'Ciclo de vida, permisos, placement integrado'],
    ['VM Placement', '22', 'Elige servidor o rechaza con motivo'],
    ['Topology Manager', '9', 'Generadores, borradores, validación'],
    ['API Gateway', '8', 'Login, seguridad, límites de tamaño'],
    ['IAM', '7', 'Tokens, roles, bloqueo por intentos, auditoría'],
    ['Monitoreo', '3', 'Estado de los servidores'],
    ['Image Catalog', '2', 'Importación de imágenes'],
], [6.6, 1.8, 7.6])
p('Comandos (desde cmd, en la carpeta del repositorio):')
cmd('scripts\\pruebas_modulo.cmd iam')
cmd('scripts\\pruebas_modulo.cmd slices')
p('La evidencia de «todo en verde» está en docs/presentacion/evidencias/prueba3_verificar.txt.')
decir('Antes de probar el sistema completo, cada módulo se prueba por separado. Por ejemplo, la prueba '
      'test_throttle_and_input_secrecy del IAM es la versión unitaria del bloqueo por intentos que vimos en la prueba 1.')

# ------------------------------------------------------------------ prueba 4
doc.add_heading('6. Prueba 4 · Despliegue completo de un slice', level=1)
p('«¿Se puede crear un slice completo, de principio a fin?»', italic=True, color=TEAL)
p('Es el flujo principal: participan la web, el gateway, IAM, el Slice Manager, el VM Placement, el Platform Manager '
  'y los drivers. Se espera que el slice quede READY, con los eventos en orden (PREPARED → NETWORK_READY → READY) y '
  'cada VM en el servidor que decidió el placement.')
doc.add_heading('Evidencia en OpenStack (slice lineal_placement_decide_2_I)', level=2)
tabla(['VM', 'Worker (decidido por el placement)', 'Internet'], [
    ['n1', 'worker1', 'No'], ['n2', 'worker2', 'Sí'], ['n3', 'worker3', 'No']], [3.0, 8.0, 5.0])
p('JSON guardado por el orquestador después del placement: cada VM lleva «host» (el worker elegido) y «zone». El '
  'orquestador se lo envía a Nova como availability_zone = "nova:worker1", para que la VM quede en ese worker exacto.')
p('Para verlo en vivo (dentro del app server, con el token cargado):')
cmd('curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/v1/slices/eb711157e4144bafa089f6d0df85975b '
    '| python3 -m json.tool')
p('Y en Horizon (Admin → Compute → Instancias), la columna Host coincide con el JSON.')
doc.add_heading('Cómo se crea un slice por la API (formato del JSON)', level=2)
p('El cuerpo tiene course_id (curso, que IAM valida) y spec (la topología): provider, networks (un enlace por '
  'conexión, con su subred) y vms (imagen, vCPU, RAM, disco y sus interfaces). Si no se indica «host», lo decide el '
  'VM Placement. El encabezado Idempotency-Key evita crear dos slices si la misma solicitud se envía dos veces.')
decir('Creamos el slice y el orquestador hizo todo en orden: reservó recursos, creó las redes y las VMs, y el '
      'placement decidió el worker de cada una. Lo confirma OpenStack en Horizon: cada VM está en el worker que dice '
      'el JSON.')

# ------------------------------------------------------------------ prueba 5
doc.add_heading('7. Prueba 5 · Fallo a mitad del despliegue y borrado', level=1)
p('«¿Qué pasa si algo falla a mitad del despliegue, y al borrar un slice?»', italic=True, color=TEAL)
p('Los recursos sin dueño consumen capacidad hasta agotar los servidores. Si un paso falla, el Slice Manager '
  'reintenta y, si no puede, deshace lo que alcanzó a crear (compensación).')
doc.add_heading('Lámina 1: un despliegue que falla se deshace solo', level=2)
p('Se creó a propósito un slice incompatible (prueba_borrado): imágenes Ubuntu con un flavor de disco muy chico.')
tabla(['Hora', 'Evento'], [
    ['08:13:52', 'Crea el proyecto g5-66aef09e…'],
    ['08:13:54–55', 'Crea las redes n1-n2 y n2-n3 con sus subredes'],
    ['08:13:55–56', 'Crea los 4 puertos'],
    ['08:13:57–58', 'Crea las VMs n1 y n2'],
    ['—', 'Nova rechaza n3: «Flavor\'s disk is too small for requested image»'],
    ['08:14:21', 'Borra todo (compensación) → FAILED_CLEANED, reservas en 0'],
], [3.2, 12.8])
p('Nuestro registro:')
cmd('ssh g5-app "docker exec -i g5-app-platform-manager-1 python - 66aef09ed97f44cb922b5e18c55a4f8d '
    '< ~/g5-app/scripts/eventos_slice.py"')
p('Confirmación independiente, desde OpenStack (headnode, con el openrc de admin). Las VMs en Nova se llaman '
  'g5-<primeros 8 caracteres del slice>-<vm>:')
cmd('openstack server list --all-projects --deleted --name g5-66aef09e --long')
cmd('openstack server event list <ID-de-la-VM>')
cmd('openstack project list | grep 66aef09e || echo "proyecto borrado"')
p('También hay dos fallos anteriores registrados: os-lineal (Nova «No valid host», con compensación) y ubuntu-2vm '
  '(Linux, 3 reintentos por falta de disco y luego limpieza):')
cmd('ssh g5-app "docker exec -i g5-app-platform-manager-1 python - fallidos < ~/g5-app/scripts/eventos_slice.py"')
decir('Creamos a propósito un slice incompatible. El orquestador alcanzó a crear el proyecto, las redes, los puertos y '
      'dos VMs; cuando Nova rechazó la tercera, deshizo todo. Y no lo decimos solo nosotros: OpenStack confirma que '
      'esas VMs existieron y fueron borradas, y que ya no queda ni el proyecto ni las redes.')
doc.add_heading('Lámina 2: borrar un slice libera todo', level=2)
bullets(['Antes: las VMs existen (procesos QEMU en Linux o instancias en Horizon).',
         'Se borra desde la web o por consola → DELETED en segundos.',
         'Después: «Reservas que siguen activas para este slice: 0» y los servidores sin procesos del slice.'])
cmd('ssh -t g5-app "cd ~/g5-app && python3 scripts/smoke_gateway_slices.py --user admin123 --delete <ID>"')
cmd('ssh g5-app "docker exec -i g5-app-platform-manager-1 python - <ID> < ~/g5-app/scripts/eventos_slice.py"')

# ------------------------------------------------------------------ prueba 6
doc.add_heading('8. Prueba 6 · Conectividad, Internet y SSH', level=1)
p('«¿Las VMs se comunican y salen a Internet?»', italic=True, color=TEAL)
p('Se usa el slice de OpenStack lineal_placement_decide_2_I: n1 (worker1), n2 (worker2, con Internet) y n3 (worker3). '
  'Como cada VM está en un worker distinto, la comunicación es entre servidores. Los enlaces se crearon sin IP, así '
  'que primero se asignan a mano:')
tabla(['VM', 'Interfaz', 'Comando'], [
    ['n1', 'ens3 (hacia n2)', 'sudo ip addr add 192.168.50.1/24 dev ens3'],
    ['n2', 'ens4 (hacia n1)', 'sudo ip addr add 192.168.50.2/24 dev ens4'],
    ['n2', 'ens5 (hacia n3)', 'sudo ip addr add 192.168.60.2/24 dev ens5'],
    ['n3', 'ens3 (hacia n2)', 'sudo ip addr add 192.168.60.3/24 dev ens3'],
], [1.6, 4.0, 10.4])
p('Antes, ip -br a muestra cuáles son las interfaces de los enlaces (sin IPv4). La de n2 con 10.60.10.x es la de '
  'Internet y no se toca.')
doc.add_heading('Lámina 1: las VMs se comunican entre servidores', level=2)
bullets(['En n1: ping -c3 192.168.50.2 → n2 en otro worker, 0 % de pérdida.',
         'En n3: ping -c3 192.168.60.2 → n2, 0 % de pérdida.'])
doc.add_heading('Lámina 2: Internet solo para la autorizada, y SSH', level=2)
bullets(['En n2 (con Internet): ping -c3 8.8.8.8 → responde.',
         'En n1 (sin Internet): ping -c3 8.8.8.8 → «Network is unreachable».',
         'SSH a n2 desde la PC: ssh -J g5-gw alumno@10.60.10.<X> (la IP pública de n2 se ve en Horizon).'])
decir('Solo n2 pidió Internet: tiene una interfaz en la red pública de OpenStack y su grupo de seguridad permite SSH. '
      'n1 y n3 no tienen salida. Entramos pasando por el gateway del laboratorio porque la VPN del curso no tiene '
      'ruta hacia la red pública de OpenStack.')

# ------------------------------------------------------------------ preguntas
doc.add_heading('9. Preguntas probables y cómo responderlas', level=1)
qa = [
    ('¿Cómo sé que el script no tiene el resultado escrito de antemano?',
     'El script solo envía la solicitud y compara: la columna «obtenido» es el código que devuelve el servidor, con su '
     'mensaje (por ejemplo «not_authorized» o «too_many_attempts»), que sale del IAM. La prueba de excepciones falló '
     'la primera vez (31/34) y tuvimos que corregir el código: un script inventado nunca fallaría. Además, los mismos '
     'casos se repitieron a mano con curl, y la compensación se confirmó con los registros del propio OpenStack.'),
    ('¿Qué diferencia hay entre 4xx y 5xx?',
     '4xx: el error es del cliente y el sistema lo detectó (datos inválidos, sin permiso, no existe). 5xx: el error es '
     'del servidor; un 500 es una excepción no manejada. Por eso, ante un body malformado, nunca debe salir un 500.'),
    ('¿Qué es la compensación?',
     'Si un paso del despliegue falla y no se puede reintentar, el orquestador borra en orden inverso todo lo que '
     'alcanzó a crear (VMs, puertos, redes, proyecto) y libera las reservas. El slice queda en FAILED_CLEANED.'),
    ('¿Por qué responden 404 en vez de 403 a los recursos ajenos?',
     'Para no revelar que el recurso existe. Un atacante que recibe 403 sabe que acertó un ID; con 404 no obtiene nada.'),
    ('¿Por qué el SSH pasa por el gateway?',
     'La VPN del curso no tiene ruta hacia la red pública de OpenStack (10.60.10.0/24). Está pendiente con el JP. El '
     'acceso desde fuera funciona; solo cambia el camino.'),
    ('¿Qué no está implementado todavía?',
     'La edición de slices ya desplegados (agregar o quitar VMs en caliente). Y una VM que hace de switch entre VMs '
     'de servidores distintos depende de cómo aprende las MAC el switch del laboratorio; está en consulta con el JP.'),
]
for q, a in qa:
    doc.add_heading(q, level=3)
    p(a)

doc.add_heading('10. Archivos de apoyo', level=1)
bullets([
    ('PPT: ', 'docs/presentacion/Plan_de_Pruebas_G5.pptx'),
    ('Scripts de prueba: ', 'scripts/pruebas_seguridad.py, scripts/pruebas_excepciones.py, scripts/pruebas_modulo.cmd, '
                            'scripts/eventos_slice.py'),
    ('Evidencias guardadas en el app server: ', '~/g5-app/evidencias/ (seguridad.txt, excepciones.txt, '
                                                'excepciones_antes_de_corregir.txt)'),
    ('Evidencia de la prueba 3: ', 'docs/presentacion/evidencias/prueba3_verificar.txt'),
])

doc.save(OUT)
print('ok')
