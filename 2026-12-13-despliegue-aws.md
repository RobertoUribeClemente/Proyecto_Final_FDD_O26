# Despliegue en AWS: propuesta

**Estado:** propuesta, pendiente de la aprobación de Natalia. No se ha creado nada en AWS.
**Corresponde a:** Tarea 13 del [plan de implementación](2026-12-09-heardle-implementacion.md).

Cuesta unos **2 USD hasta la presentación** y unos **20 USD si se deja un mes**. Se paga con
los 100 USD de crédito con los que se abrió la cuenta, que al 13 de diciembre siguen completos.

## Qué se crearía

Todo en el proyecto de AWS del equipo, en `us-east-2`, donde ya está el bucket.

| Pieza | Elección | Por qué |
| --- | --- | --- |
| Servidor | EC2 `t3.small` (2 CPU, 2 GB), Ubuntu 24.04 | Está en el plan gratuito y usa la misma arquitectura en la que se probó el proyecto |
| Disco | 20 GB gp3, cifrado | Alcanza para Docker y las imágenes |
| Dirección | IP fija (Elastic IP) y dominio de `sslip.io` | El enlace no cambia al reiniciar; el dominio es gratis |
| Puertos abiertos | 80 y 443 | El 8000, Postgres y Redis quedan cerrados |
| Administración | Session Manager, con un rol de IAM mínimo | Se entra sin abrir el puerto 22 ni compartir llaves SSH |
| Aviso | Alerta de gasto a los 10 USD | Para enterarnos antes de consumir el crédito |

El plan original abría el puerto 22. Session Manager no tiene costo extra en EC2 y funciona
desde cualquier red. Si el plan gratuito no lo permite, se usaría SSH solo desde la IP de
quien administra.

## Costo estimado

Precios de lista de `us-east-2`, consultados el 13 de diciembre de 2026, en USD:

| Concepto | Por hora | 3 días | 30 días |
| --- | --- | --- | --- |
| `t3.small` | 0.0208 | 1.50 | 14.98 |
| IP pública | 0.0050 | 0.36 | 3.60 |
| Disco de 20 GB | 0.0022 | 0.16 | 1.60 |
| **Total** | **0.0280** | **2.02** | **20.18** |

- A ese ritmo, el crédito duraría unos 148 días. No incluye el tráfico, que debería ser mínimo.
- La cuenta está en el plan gratuito, que vence el 12 de junio de 2027 o al agotarse el
  crédito. En ese momento AWS
  [suspende la cuenta](https://aws.amazon.com/free/free-tier-faqs/); no cobra, salvo que se
  cambie al plan de pago.
- Apagar el servidor no detiene todo el costo: la IP y el disco se cobran hasta borrarlos.

**Alternativas revisadas:** `t4g.small` ahorra unos 3 USD al mes, pero usa ARM y habría que
probar ahí las imágenes. `m7i-flex.large` tiene 8 GB, pero costaría unos 74 USD al mes.

## Pasos

1. Crear el rol, las reglas de red, el servidor, la IP y la alerta.
2. Instalar Docker, clonar `main` y crear `.env` con contraseña propia y `AUDIO_PROVIDER=mock`.
3. Levantar el juego con `docker compose --profile cloud up -d --build`.
4. Comprobar HTTPS, una partida desde dos dispositivos, que los demás puertos estén cerrados
   y que `AUDIO_PROVIDER=off` retire el audio.
5. Probar el audio de Apple con un mazo chico.
6. Cuando el mazo definitivo esté en `main`: vaciar la base, conservar los certificados y
   cambiar a `AUDIO_PROVIDER=apple`.
7. Registrar en el README y en `BITACORA.md` lo que se hizo, la fecha y el costo.
8. Borrar el servidor, el disco y la IP cuando el proyecto esté calificado.

## Riesgos

- **Apple podría responder distinto a un servidor de AWS.** No se ha probado; por eso el paso 5
  no espera al mazo definitivo.
- **El certificado podría fallar.** `sslip.io` es un dominio compartido y su emisión tiene
  límites. Conviene desplegar con días de margen.
- **Cualquiera con el enlace puede entrar a jugar.** El juego no tiene cuentas de usuario.
- **Plan B para la demo:** correr el juego en una laptop y tener el video de respaldo.

## Qué decide Natalia

1. ¿De acuerdo con usar el crédito para esto, con el costo de arriba?
2. ¿De acuerdo con que Roberto cree las piezas de la tabla en el proyecto compartido?
3. ¿Hasta cuándo se deja en línea? Propuesta: hasta tener calificación.

Aprobar el PR de este documento autoriza los pasos 1 a 7. Antes del paso 8 se vuelve a avisar.
