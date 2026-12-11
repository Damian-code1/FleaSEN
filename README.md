<div align="center">

<img src="src/fleasen/assets/fleasen.png" width="112" alt="FleaSEN">

# FleaSEN

**Cambia objetos de Roblox por otros, en local, sin tocar nada del juego.**

Todo el crédito es para **[@evoosen](https://github.com/evoosen)**.

</div>

---

## Qué hace

Pones la ID de un objeto que ya llevas puesto y la ID de otro objeto de Roblox.
FleaSEN escribe el segundo encima del primero dentro de la caché del cliente, y
a partir de ahí Roblox te muestra el objeto nuevo.

El cambio ocurre **sólo en tu máquina**: nadie más ve nada distinto, no se sube
nada a ningún servidor y no se toca ningún archivo del instalador de Roblox.
No hay proxy, no hay certificados y no se relanza el cliente.

## Cómo funciona

Roblox guarda cada objeto que descarga en su propia caché, en tu disco
(`%LOCALAPPDATA%\Roblox\rbx-storage.db` y la carpeta `rbx-storage`). Cada
entrada es una cabecera `RBXH` seguida del cuerpo del archivo.

1. FleaSEN descarga de Roblox los bytes del objeto que llevas puesto.
2. Busca en tu caché la entrada que contiene exactamente esos bytes. Así no hay
   que adivinar cómo se calcula la clave de la caché: la entrada se encuentra
   por su contenido.
3. Guarda una copia de esa entrada en
   `%LOCALAPPDATA%\FleaSEN\cache-backups`.
4. Descarga los bytes del objeto nuevo y los escribe en esa entrada, dejando la
   cabecera intacta y corrigiendo el tamaño.

Dos consecuencias, dichas tal cual:

- El objeto que quieres cambiar **tiene que haberse cargado al menos una vez**
  en el juego. Si no está en la caché, la regla queda en «esperando carga».
- Roblox tiene que estar **cerrado** al aplicar: mientras corre, tiene la base
  de datos tomada.

Para pedir los bytes a Roblox hace falta una sesión, así que FleaSEN te pide tu
cookie `.ROBLOSECURITY` y la pega **sólo en memoria**: no se escribe en disco,
no aparece en el registro y no va a ningún sitio que no sea `roblox.com`.

## Requisitos

- Windows 10 o 11
- Roblox Player instalado (Microsoft Store / Xbox GDK también vale)
- Para compilar: [uv](https://docs.astral.sh/uv/) y Python 3.14

## Usar la versión compilada

Descarga `FleaSEN.exe`, ábrelo y:

1. Entra una vez a cualquier juego con el objeto puesto, para que Roblox lo
   guarde en su caché. Después cierra Roblox.
2. Ve a **Reemplazos** y añade una regla: *ID puesta* → *ID nueva*.
3. Pega tu cookie `.ROBLOSECURITY` en esa misma página y pulsa **Usar cookie**.
4. Pulsa **Aplicar reemplazos**. **Deshacer todo** devuelve cada entrada a sus
   bytes originales.
5. En **Actividad** ves qué pasó con cada regla y el registro completo.

Los perfiles se guardan en `%LOCALAPPDATA%\FleaSEN\profiles` y se pueden
exportar e importar como JSON.

## Compilar desde el código

```bash
uv sync --all-groups
uv run fleasen                      # ejecutar desde el código
uv run ruff check .                 # linter
uv run ruff format .                # formato
uv run pyright                      # tipos
uv run pytest                       # pruebas
uv run python scripts/make_icon.py  # regenerar el icono
uv run pyinstaller FleaSEN.spec     # compilar a dist/FleaSEN.exe
```

El ejecutable queda en `dist\FleaSEN.exe`, en un solo archivo, sin consola.

## Ajustes

| Sección | Qué controla |
| --- | --- |
| Roblox | Cerrar el cliente al salir de FleaSEN |
| Aspecto | Acento, opacidad, desenfoque, fondo con imagen, nieve, animaciones |
| Aplicación | Abrir al arrancar, bandeja, avisos, inicio con Windows |
| Diagnóstico | Guardar un informe con ajustes, reglas, caché y registro |
| Mantenimiento | Vaciar la caché, abrir la carpeta de datos, restablecer |

## Si algo no va

- **«esperando carga»**: ese objeto no está en la caché. Entra a un juego con
  él puesto, cierra Roblox y aplica otra vez.
- **«Close Roblox and apply again»**: el cliente sigue abierto y tiene la base
  de datos tomada.
- **401 al aplicar**: la cookie no está puesta o ya no vale. Pégala de nuevo.
- **Vaciar la caché borra los reemplazos**: hay que volver a cargar el objeto y
  aplicar otra vez.
- **El antivirus se queja**: un ejecutable de PyInstaller sin firmar es un
  patrón que Defender marca; añade la carpeta a las exclusiones.
- Los registros están en `%LOCALAPPDATA%\FleaSEN\logs\fleasen.log`, y
  *Ajustes → Diagnóstico* escribe un informe completo junto a ellos.

## Créditos

**[@evoosen](https://github.com/evoosen)** — todo.

## Licencia

GPL-3.0. FleaSEN deriva de Fleasion, también bajo GPL-3.0; el texto completo de
la licencia está en [LICENSE](LICENSE) y se conserva tal cual exige esa licencia.
