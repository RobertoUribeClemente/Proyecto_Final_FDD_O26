# Bitácora — Proyecto Final FDD O26

## Formato de entradas

Registrar solo trabajo relevante que no esté evidenciado por commits, PRs, issues o revisiones. Cada entrada debe indicar fecha, persona responsable, trabajo concreto y una liga a evidencia en el repositorio o a evidencia ya comprometida.

## 2026-11-19 — Natalia y Roberto Uribe — Audiomack descartado como fuente de datos

Natalia y Roberto contactaron al soporte de Audiomack para solicitar acceso a su API. Roberto redactó el correo. Audiomack respondió:

> "At this time, we don't have a public API and aren't granting access to our internal API."

Es decir, Audiomack **no cuenta con una API pública** y **no está otorgando acceso a su API interna (privada)**, por lo que no podemos usarla como fuente de datos para el proyecto.

Evidencia: [img/Evidencia-Audiomack.jpg](img/Evidencia-Audiomack.jpg)

## 2026-12-12 — Natalia — Configuración de AWS

Natalia creó la cuenta de AWS con el plan Free y recibió 100 USD en créditos iniciales. Configuró AWS CLI con autenticación temporal mediante un perfil y creó un bucket privado de S3 en `us-east-2`, con el acceso público bloqueado y cifrado SSE-S3.

## 2026-12-12 — Natalia — Prueba de RawStore en S3

Natalia cargó un JSON sintético con RawStore, verificó que el contenido almacenado en S3 coincidía con el original y comprobó que se rechazó un segundo intento de escritura sobre la misma clave.

El [PR #16](https://github.com/RobertoUribeClemente/Proyecto_Final_FDD_O26/pull/16) documenta los cambios de dependencias para la autenticación. La configuración de AWS y la prueba en S3 se realizaron fuera del repositorio.

## 2026-12-12 — Natalia — Invitación de acceso a AWS

Natalia envió a Roberto una invitación para acceder al proyecto en AWS. Roberto confirmó que la aceptó en su revisión del [PR #17](https://github.com/RobertoUribeClemente/Proyecto_Final_FDD_O26/pull/17).
