# Sellbird en español

Guía corta para usar Sellbird desde España: arrancarlo en Windows, sacar una
lista de empresas para llamar y visitar, y dejarlo configurado para que no
pueda enviar nada sin ti.

## Arrancarlo en Windows

Hace falta Python 3.11 o superior. En PowerShell, dentro de la carpeta de
Sellbird:

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
Copy-Item docs\es\sellbird.es.yaml sellbird.local.yaml
.venv\Scripts\python.exe -m sellbird status
```

`sellbird.local.yaml` es tu configuración: no se sube a git y manda sobre
`sellbird.yaml`. Cambia en ella los datos de ejemplo por los tuyos.

Si Windows bloquea `sellbird.exe` («Una directiva de Control de aplicaciones
bloqueó este archivo» o «Acceso denegado»), no hace falta tocar la directiva:
todos los comandos funcionan igual con `python -m sellbird` delante, como en
los ejemplos de esta guía.

| Para | Comando |
|---|---|
| Ver cómo está todo | `.venv\Scripts\python.exe -m sellbird status` |
| Sacar la lista de empresas | `.venv\Scripts\python.exe -m sellbird lists` |
| Abrir el panel web | `.venv\Scripts\python.exe -m sellbird dashboard` |

El panel imprime un enlace privado a `http://127.0.0.1:5555`; ábrelo en tu
navegador. Está en inglés.

`sellbird run` pone en marcha el ciclo completo (buscar, escribir, enviar). No
lo necesitas para sacar listas. Con el canal de correo apagado no envía ni
pone nada en cola, pero sí puede redactar borradores.

## Modo «solo listas»

`sellbird lists` busca en OpenStreetMap las empresas de los segmentos y
provincias que digas en `lists:` y escribe `data\exports\lists.csv`. No guarda
nada en la base de datos y no escribe a nadie. Detalle completo en
[docs/lists.md](../lists.md).

Columnas: `segmento`, `provincia`, `nombre`, `direccion`, `localidad`,
`telefono`, `correo_publico`, `web`, `estado_contacto`, `notas`, `fuente`.

- **El estado lo llevas tú.** Abre el CSV, escribe «Llamado», «Visitado» o lo
  que toque en `estado_contacto` y `notas`, y guarda. Al volver a lanzar el
  comando se conserva lo que escribiste y se añaden las empresas nuevas.
- **No contactar.** Lo que pongas en `compliance.do_not_contact` (un dominio o
  una dirección) sale marcado como «No contactar».
- **Es un punto de partida.** OpenStreetMap solo tiene lo que han añadido sus
  voluntarios: unas decenas de empresas por provincia. Muchas filas son
  solo un nombre y un punto en el mapa: menos de un tercio trae teléfono, y
  muy pocas traen correo.
- **Si un servidor falla.** Los servidores públicos se caen a menudo. El
  comando reintenta, y si una provincia se queda sin buscar lo dice al final;
  vuelve a lanzarlo con `--area Murcia` (la que falte) y el resto se conserva.

## Lo que la configuración en español deja puesto

| Ajuste | Valor | Qué hace |
|---|---|---|
| `language` | `"es"` | Correos y respuestas en español de España; listas en español |
| `channels.email.enabled` | `false` | Sellbird no envía nada, no pone correos en cola y no lee respuestas |
| `channels.email.require_approval` | `true` | Cuando lo enciendas, cada correo espera tu visto bueno |
| `channels.email.max_daily_sends` | `10` | Tope diario |
| `compliance.opt_out_line` | «Si prefieres que no te escriba, dímelo sin problema.» | Aviso de baja al pie de cada correo en frío |
| `compliance.require_postal_address` | `false` | No pide dirección postal en el pie (es una norma de EE. UU.) |
| `compliance.do_not_contact` | lista vacía | A quién no se escribe nunca |

Las respuestas que piden la baja en español («no me escribáis más», «dadme de
baja», «no me interesa») se reconocen por regla, sin pasar por el modelo, y las
amenazas legales o quejas van directamente a una persona.

## Antes de enviar un solo correo

En España, el correo comercial a quien no lo ha pedido necesita consentimiento
previo, también si el destinatario es una empresa (LSSI, art. 21). Un correo
publicado en un mapa o en una web no es un permiso. Consulta tu caso con tu
asesoría antes de encender el canal de correo. Llamar o visitar no pasa por
esa norma.

Y en lo técnico: un dominio de envío aparte del principal, con SPF, DKIM y
DMARC (`sellbird warmup` los comprueba), y unas semanas de calentamiento.
