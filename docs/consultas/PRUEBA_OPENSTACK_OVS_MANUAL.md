# Probar una VM como switch en OpenStack

El platform-manager promovido en VNRT pasó su comprobación de salud, leyó el inventario de OpenStack y llegó al agente de ovs2. Esta guía permite comprobar el recorrido de paquetes con una topología elegida por el evaluador. La prueba de invitados en el despliegue promovido queda pendiente.

## Crear el slice

1. En **Topologías**, selecciona **Cluster → OpenStack**. Elige cualquier VM para configurar el switch y dale al menos dos NIC de datos en segmentos distintos. Una prueba mínima usa un extremo A, la VM switch y un extremo B. En una topología mayor elige un par cuyo único camino pase por esa VM. Evita ciclos de capa 2 para la primera prueba.
2. Marca **Sin IP** en cada enlace o bus que conectarás al puente. Usa una imagen con acceso administrativo por consola y Open vSwitch instalado para la VM switch. Confirma `ovs-vsctl --version`. Si la imagen requiere instalar paquetes, prepara una imagen adecuada o proporciona acceso al repositorio de paquetes. En un borrador nuevo el puente se configura manualmente. Si importas un borrador antiguo, desmarca **Configuración OVS automática del borrador anterior**.
3. Permite **ICMP entrante** desde la subred IPv4 de prueba en los extremos y en la VM switch. Conserva la salida que permita ese tráfico. Las reglas de la VM switch también se aplican a los paquetes que reenvía. Para ensayar otros protocolos configura las reglas correspondientes. Los circuitos filtrados de esta versión permiten ARP y aplican reglas IPv4; usa IPv4 para esta verificación.
4. Usa **Servidor** para distinguir dos casos. Primero coloca ambos extremos de un enlace en el mismo worker con capacidad. Después repite con los extremos de un enlace en workers distintos. Guarda el borrador y despliega un **slice nuevo** con un nombre propio. Conserva el ID del slice y verifica su proyecto y la colocación real en Horizon o Nova.

## Configurar el puente en la consola de la VM elegida

Identifica las NIC de datos comparando `ip -br link` con las MAC de `openstack port list --server ID_DE_LA_VM`. Si la VM tiene Internet, conserva esa NIC fuera del puente. En los puertos de datos comprueba que no haya direcciones IPv4 configuradas. Neutron puede mostrar una reserva interna de IPAM aun para un enlace **Sin IP**. La comprobación del direccionamiento del invitado se hace dentro de la VM.

Ejemplo para dos puertos. Sustituye los nombres por las NIC verificadas en **esa VM** y añade cada NIC de datos adicional con el mismo procedimiento.

```bash
sudo ovs-vsctl --may-exist add-br br0
sudo ovs-vsctl --may-exist add-port br0 NIC_DATOS_A
sudo ovs-vsctl --may-exist add-port br0 NIC_DATOS_B
sudo ip link set NIC_DATOS_A up
sudo ip link set NIC_DATOS_B up
sudo ip link set br0 up
sudo ovs-vsctl list-ports br0
```

En A y B asigna direcciones distintas de una misma subred libre a sus NIC de prueba, por ejemplo `192.0.2.11/24` y `192.0.2.12/24`. No necesitan puerta de enlace para comunicarse a través del puente. Un ping que falla antes de agregar los puertos y funciona después, junto con las MAC aprendidas en `sudo ovs-appctl fdb/show br0`, demuestra el papel de la VM switch.

## Evidencia del recorrido por ovs2

Anota worker, MAC y VLAN de transporte para cada NIC del recorrido. Usa `openstack server show ID -c OS-EXT-SRV-ATTR:host`, `openstack port show ID -c mac_address -c network_id` y `openstack network show ID -c provider:segmentation_id` desde la shell administrativa de headnode. En ovs2, ens5 llega a worker1, ens6 a worker2 y ens7 a worker3. Usa captura Ethernet con etiquetas VLAN (`sudo tcpdump -eni ens5 'vlan and (arp or icmp)'`, cambiando interfaz según la colocación). Arranca la captura, provoca una resolución ARP nueva y envía tres pings.

- **Mismo worker.** Busca solicitud y respuesta sobre el puerto de ese worker con las VLAN correspondientes a ambas NIC. Esto permite detectar un atajo local aunque el ping funcione.
- **Workers distintos.** Busca la misma conversación en los uplinks y VLAN de los workers que participan. Para un recorrido a través de la VM switch, incluye los dos enlaces que une su puente. El puente conserva las MAC de A y B al reenviar el unicast. Después del aprendizaje, ese unicast debe aparecer solo en los circuitos de su camino. Comprueba también que no aparezca en ens8 hacia MPLink2.
- **Control opcional con dos VMs.** Para un único enlace privado directo entre dos VMs, el repo incluye `scripts/vnrt_check_ovs2_path.sh MAC_A VID_A MAC_B VID_B`. En una topología con una VM intermedia, las MAC finales y las NIC de cada salto son distintas; usa las capturas por enlace descritas arriba.

Guarda el nombre y el ID del slice, la colocación real, las reglas, la tabla de MAC del puente y las capturas. Registra por separado el resultado de Internet o DHCP si habilitaste esa opción. La última ruta observada del headnode hacia Internet utiliza ens4/MPLink2. La aceptación extremo a extremo del tráfico de Internet sigue pendiente.
