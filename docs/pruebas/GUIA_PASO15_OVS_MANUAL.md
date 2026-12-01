# Guía: VM como switch configurada a mano (Ex2, paso 15.b)

El guion pide configurar **VM4 como Open vSwitch a mano**, después de desplegar el slice, usando sus interfaces de datos
sin IP. La plataforma **no necesita que se marque la VM**: toda VM con **dos o más enlaces «Sin IP»** queda preparada
para conmutar, en Linux y en OpenStack.

## Qué prepara el orquestador y qué hace el alumno

| Pieza | Quién | Qué |
|---|---|---|
| Enlaces sin IP | Editor (alumno) | Clic en cada enlace → **«Sin IP»** (se dibuja punteado) |
| Puertos de enlace de la VM que conmuta | Orquestador | **OpenStack:** sin port security (sin antispoofing de MAC ni security group). **Linux:** sin bridge de reglas |
| Alias de MAC en su servidor | Orquestador | Si sus vecinas están en otro servidor (caso D). Si la VM no llega a conmutar, no tiene efecto |
| Límite de broadcasts | Orquestador | Cada enlace solo llega a los servidores que lo usan |
| Reglas de los extremos y de la NIC de Internet | Orquestador | Se aplican igual que siempre |
| Open vSwitch dentro de la VM | **Alumno**, por VNC o SSH | Instalar, crear `br0` y agregar las interfaces de datos |
| IPs de los extremos | **Alumno** | En la subred 10.100.10.0/24 (paso 15.c) |

**Consecuencia documentada:** en los enlaces sin IP de una VM que puede conmutar, sus propias reglas no filtran esos
puertos. La VM reenvía tráfico de otras VMs, y las reglas que importan son las de los extremos. En sus enlaces con IP y
en su NIC de Internet, las reglas se aplican.

La marca «VM switch» de las plantillas (`ovs_bridge`) sigue existiendo como comodidad: además instala Open vSwitch y
arma `br0` con cloud-init.

## Pasos

1. **Editor:** arma la topología. La VM que hará de switch necesita **Salida a Internet**, para instalar Open vSwitch,
   y sus enlaces de datos marcados **«Sin IP»**. Agrega reglas de entrada ICMP desde `10.100.10.0/24` en los
   extremos y, si quieres entrar por SSH, TCP 22 desde `10.8.0.0/24` en la VM switch.
2. **Despliega** el slice (paso 11).
3. **En la VM switch:**

   ```bash
   ip -br a                     # interfaces de datos: las que no tienen IPv4; la de Internet no va al bridge
   sudo apt-get update && sudo apt-get install -y openvswitch-switch
   sudo ovs-vsctl add-br br0
   sudo ovs-vsctl add-port br0 <interfaz de datos 1>
   sudo ovs-vsctl add-port br0 <interfaz de datos 2>   # y la 3.ª si la hay (VM4 del Anexo)
   sudo ip link set br0 up
   sudo ovs-vsctl show
   ```

   Nombres habituales: Ubuntu en OpenStack, `ens3` (Internet), `ens4`, `ens5`…; Ubuntu en Linux, `inet0` (Internet),
   `eth1`, `eth2`…

   **No** agregues la interfaz de Internet a `br0`: crearía un bucle, y el guion penaliza 2 puntos por miembro.
4. **En los extremos** (paso 15.c): `sudo ip addr add 10.100.10.X/24 dev <interfaz>`.
5. **Prueba** (15.d y 15.e): `tcpdump -en -i <interfaz>` en los extremos, y `ping` desde VM1. En la VM switch,
   `sudo ovs-appctl fdb/show br0` muestra las MAC aprendidas.
