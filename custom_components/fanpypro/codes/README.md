# Códigos RF por gateway

Guarda aquí los archivos `gateway_{zona}_codes.yaml` con los raw codes capturados desde ESPHome.

> **Atención**: Esta carpeta está dentro de `custom_components/fanpypro/codes/` solo como referencia.
> Los archivos reales deben ir en `{config_dir}/custom_components/fanpypro_codes/`
> para que sobrevivan a actualizaciones de HA y de la integración.
>
> Ejemplo: `homeassistant/custom_components/fanpypro_codes/gateway_salon_codes.yaml`

## Formato

```yaml
device: gateway_salon
defaults:
  repeat: 10
  wait: 4733

ventilador_salon:
  "on": [560, -620, 280, -310, ...]
  "off": [580, -640, ...]
  luz_on: [490, -500, ...]
  luz_off: [490, -500, ...]
  luz_calida: [...]
  luz_fria: [...]
  intensidad_alta: [...]
  intensidad_baja: [...]
  velocidad1: [...]
  velocidad2: [...]
  velocidad3: [...]
  velocidad4: [...]
  velocidad5: [...]
  velocidad6: [...]
```

El campo `device` debe coincidir con el `name` del YAML de ESPHome (ej: `gateway_salon`, `gateway_cocina`, `gateway_pasillo`).

## Valores por comando individual

Si un comando necesita `repeat` o `wait` diferente al default:

```yaml
ventilador_salon:
  "on":
    raw: [560, -620, ...]
    repeat: 5
    wait: 2000
  "off": [580, -640, ...]
```

## Bit de paridad (mandos tipo Inspire)

Algunos mandos envían una trama de 30 bits (20 de dirección + 9 de comando +
1 de paridad), pero `rc_switch` solo captura 29 bits porque el último pulso se
funde con el hueco entre tramas. Al retransmitir esos 29 bits, algunos comandos
funcionan y otros no. Para reconstruir el bit de paridad al transmitir:

```yaml
defaults:
  repeat: 10
  wait: 0
  parity: odd      # none | even | odd
  parity_bits: 9   # bits finales cubiertos por la paridad (9 = comando Inspire)
```

- `parity: odd` + `parity_bits: 9` añade un bit para que los 9 bits de comando
  más el bit de paridad tengan un número impar de unos (protocolo Inspire).
- Si se omite `parity_bits`, la paridad se calcula sobre todo el código.
- Los códigos guardados siguen teniendo 29 bits: se usan tal cual para
  reconocer los eventos RF recibidos y es al generar el script de transmisión
  cuando se añade el bit de paridad.
- Si tus códigos ya se transmiten bien, no añadas estas claves (`parity: none`
  por defecto).

## Bloque `tx`: cómo transmitir cada ventilador

En algunos ventiladores no basta con la paridad: el receptor pierde también
bits del principio, o sus tiempos difieren de los de `rc_switch`. El bloque
opcional `tx` de cada ventilador describe cómo construir el envío a partir del
código capturado. Los códigos capturados **no se modifican**, porque se usan
para sincronizar con el mando físico.

```yaml
ventilador_salon:
  tx:
    method: raw    # rc_switch (por defecto) | raw
    prefix: '10'   # bits perdidos al principio
    suffix: ''     # bits fijos perdidos al final
    short: 400     # pulso corto en µs (solo raw)
    long: 1200     # pulso largo en µs (solo raw)
    gap: 6350      # pausa entre repeticiones en µs (solo raw)
    stop: 0        # pulso de cierre antes de la pausa, 0 = sin él (solo raw)
    repeat: 10
  "off":
    code: '101010101010101010110010001'
    protocol: 1
```

- La trama enviada es `prefix` + código + paridad + `suffix`.
- `parity` y `parity_bits` también se pueden indicar dentro de `tx`.
- Con `method: raw` se usa la acción `transmit_raw` del gateway.
- Sin bloque `tx`, los scripts se generan como hasta ahora.
- Solo afecta al gateway RF: Broadlink reproduce sus propias grabaciones.

## Archivos esperados

| Zona | Archivo |
|---|---|
| salón | `gateway_salon_codes.yaml` |
| cocina | `gateway_cocina_codes.yaml` |
| pasillo | `gateway_pasillo_codes.yaml` |

Deben estar en `{config_dir}/custom_components/fanpypro_codes/`

## Plantilla

Usa `gateway_template_codes.yaml` como base para crear nuevos archivos de códigos:

```bash
cp gateway_template_codes.yaml /ruta/a/homeassistant/custom_components/fanpypro_codes/gateway_mizona_codes.yaml
```
