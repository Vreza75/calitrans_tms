# Labelling guide · Guía de etiquetado

For taxonomy v1 ([TAXONOMY_V1.md](TAXONOMY_V1.md)). Para la taxonomía v1.

Label what the message asks Calitrans to do **now**, from the current message only. Ignore quoted history, signatures and disclaimers. When in doubt, mark `needs_review` rather than guess.

Etiquete lo que el mensaje pide a Calitrans **ahora**, solo con el mensaje actual. Ignore el historial citado, las firmas y los avisos legales. Si hay duda, marque `needs_review` en lugar de adivinar.

## Steps · Pasos

1. **Read the current message.** Skip anything after "On … wrote", "De:", "-----Original Message-----" or a forwarded header, unless the message is only a forward with no new text.
   **Lea el mensaje actual.** Omita lo que sigue a "El … escribió", "De:", "-----Mensaje original-----" o un encabezado reenviado, salvo que el mensaje sea solo un reenvío sin texto nuevo.
2. **Pick one primary intent:** the request that needs action first, or that carries the most consequence when several share the same urgency.
   **Elija una intención principal:** la solicitud que requiere acción primero, o la de mayor consecuencia si varias son igual de urgentes.
3. **List other intents** in `secondary_intents`, in the order they appear.
   **Anote las demás intenciones** en `secondary_intents`, en el orden en que aparecen.
4. **Set the department.** Normally it is the intent's department. If `needs_review` is true, the department is `Human Review`.
   **Asigne el departamento.** Normalmente es el de la intención. Si `needs_review` es verdadero, el departamento es `Human Review`.
5. **Set the attributes:** `language`, `critical` and `escalate`, using the rules below.
   **Asigne los atributos:** `language`, `critical` y `escalate`, con las reglas de abajo.

## Deciding between close intents · Intenciones parecidas

| If the message… | Label | Not |
| --- | --- | --- |
| Gives a new booking number, containers and delivery details to set up | `new_booking` | `booking_update` |
| Changes a date, address or reference on an existing booking | `booking_update` | `new_booking` |
| Moves an appointment, or changes gate or terminal, for an existing load | `appointment_change` | `booking_update` |
| Asks where a load or driver is, or for an ETA | `status_request` | `general_request` |
| Reports a problem the driver or truck caused | `driver_issue` | `complaint` |
| Says the customer is unhappy with Calitrans service | `complaint` | `driver_issue` |
| Asks for a price on a lane | `quote_request` | `service_inquiry` |
| Asks whether Calitrans offers a service, with no lane priced | `service_inquiry` | `quote_request` |
| Asks for, sends or corrects an invoice | `invoice` | `billing_dispute` |
| Asks when or whether a payment was made or received | `payment_inquiry` | `invoice` |
| Disagrees with a charge | `billing_dispute` | `invoice` |
| Only says thanks, confirms receipt, or is an automatic notice | `no_action` | `general_request` |

Spanish signals · Señales en español: *reserva / booking* (new_booking), *cambio / actualización* (booking_update), *cita* (appointment_change), *cancelar* (cancellation), *¿dónde está? / estatus* (status_request), *POD / comprobante de entrega* (document_request), *cotización* (quote_request), *factura* (invoice), *pago* (payment_inquiry), *cobro incorrecto / disputa* (billing_dispute), *queja / inconformidad* (complaint).

A negation never sets an intent: "no cancele la reserva" and "do not cancel" are not `cancellation`.
Una negación nunca define la intención: "no cancele la reserva" no es `cancellation`.

## Attributes · Atributos

- **language:** `en`, `es` or `mixed` for the current message. Use `mixed` only when both languages carry content in the current message. A greeting or one borrowed term, such as "booking" in Spanish text, does not make it mixed.
  **language:** `mixed` solo cuando ambos idiomas llevan contenido en el mensaje actual. Un saludo o un término prestado (por ejemplo "booking" en texto en español) no lo hace mixto.
- **critical:** true for same-business-day risk:
  - last free day today, or a cutoff or appointment today;
  - a driver waiting or stuck, or a gate closed;
  - a truck down with a load;
  - a customer threatening to stop using Calitrans.

  The words "urgent" or "ASAP" alone do not make a message critical.
  **critical:** verdadero ante riesgo para el mismo día hábil. "Urgente" por sí solo no basta.
- **escalate:** true for every complaint and billing dispute, legal or insurance threats, and critical exceptions that put service or charges at risk.
  **escalate:** verdadero para toda queja y disputa de facturación, amenazas legales o de seguros, y excepciones críticas que ponen en riesgo el servicio o los cobros.
- **needs_review:** true when the message cannot be assigned one intent or department alone: no reference and no detail ("Can you check this?"), or two intents of equal weight for different departments.
  **needs_review:** verdadero cuando el mensaje no permite asignar una sola intención o departamento.

## Data rules · Reglas de datos

- Synthetic fixtures use invented companies, people, addresses and identifiers only. They may use real public terminal and port names.
- Real customer email is labelled only under a separate owner authorization that names the mailboxes, date window, restricted storage outside Git, the labellers and retention. It never enters this repository.
- Record the taxonomy version on every labelled item.
