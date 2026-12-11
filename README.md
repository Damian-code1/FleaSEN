<div align="center">

<img src="src/fleasen/assets/fleasen.png" width="112" alt="FleaSEN">

# FleaSEN

**Cambia objetos de Roblox por otros, en local, sin tocar nada del juego.**

Todo el crédito es para **[@evoosen](https://github.com/evoosen)**.

</div>

---

## Qué hace

Pones la ID de un objeto que ya llevas puesto y la ID de otro objeto de Roblox.
FleaSEN hace que tu cliente descargue el segundo en lugar del primero. Si dejas
la casilla de reemplazo vacía, el objeto simplemente desaparece.

El cambio ocurre **sólo en tu máquina**: nadie más ve nada distinto, no se sube
nada a ningún servidor y los archivos de Roblox no se modifican.

## Cómo funciona

1. FleaSEN levanta un proxy local en `127.0.0.1:58443` y genera su propia CA.
2. Esa CA se añade al `ssl/cacert.pem` de tu instalación de Roblox.
3. Cuando abres Roblox, FleaSEN lo vuelve a lanzar con las variables de proxy
   puestas, sin tocar el archivo `hosts` ni pedir permisos de administrador.
4. Roblox pide sus objetos a `assetdelivery.roblox.com/v1/assets/batch`.
   FleaSEN reescribe las IDs de ese lote según tu perfil activo y deja pasar
   todo lo demás byte a byte.

## Requisitos

- Windows 10 o 11
- Roblox Player instalado (Microsoft Store / Xbox GDK también vale)
- Para compilar: [uv](https://docs.astral.sh/uv/) y Python 3.14

## Usar la versión compilada

Descarga `FleaSEN.exe`, ábrelo y:

1. Ve a **Reemplazos** y añade una regla: *ID puesta* → *ID nueva*.
2. Pulsa **Encender**.
3. Abre Roblox como siempre. FleaSEN lo relanza por el proxy y vacía la caché
   para que los objetos se vuelvan a pedir.
4. En **Actividad** ves cada cambio en el momento en que ocurre.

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
| Interceptación | Encender o apagar el proxy |
| Roblox | Vaciar caché al entrar y al salir, relanzar y cerrar el cliente |
| Aspecto | Acento, opacidad del cristal, desenfoque, animaciones |
| Aplicación | Abrir al arrancar, bandeja, avisos, inicio con Windows |
| Avanzado | Transporte de salida, conexiones simultáneas, reenvío sin tocar |
| Mantenimiento | Vaciar la caché, abrir la carpeta de datos, restablecer |

## Si algo no va

- **Roblox no arranca por el proxy**: enciende FleaSEN *antes* de abrir Roblox.
- **El objeto no cambia**: deja activado «Vaciar la caché de Roblox al entrar»;
  si no, el cliente usa la copia que ya tenía guardada.
- **No conecta**: en *Ajustes → Avanzado* prueba «IP directa» o «Proxy del
  sistema».
- **El antivirus se queja**: un ejecutable de PyInstaller sin firmar y un proxy
  TLS local es un patrón que Defender marca; añade la carpeta a las exclusiones.
- Los registros están en `%LOCALAPPDATA%\FleaSEN\logs\fleasen.log`.

## Créditos

**[@evoosen](https://github.com/evoosen)** — todo.

## Licencia

GPL-3.0. FleaSEN deriva de Fleasion, también bajo GPL-3.0; el texto completo de
la licencia está en [LICENSE](LICENSE) y se conserva tal cual exige esa licencia.
