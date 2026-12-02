# Consuming pyatmo webhook processing from Home Assistant

Implementation guide for wiring `pyatmo`'s webhook support into the Home Assistant Netatmo
integration.

Both halves of this document are **verified against source**: the pyatmo contract was measured
against the implementation, and the Home Assistant details were read from
`homeassistant/components/netatmo/` at HA `b955e776e78` (which pinned `pyatmo==9.5.0` at the
time); file and line references below are to that revision.

---

## 0. What the integration does today

Worth establishing first, because it is not what the pyatmo-side design assumes.

**The integration does not touch pyatmo model objects from webhooks.** `async_handle_webhook`
(`webhook.py:50`) decodes the payload and fans it out over dispatcher signals
`signal-netatmo-webhook-{event_type}`. Each platform then parses the **raw payload** and writes HA
entity attributes directly:

- `climate.py:247 handle_event` — reads `data["home"]["rooms"][…]["therm_setpoint_mode"]` and sets
  `_attr_hvac_mode`, `_attr_preset_mode`, `_attr_target_temperature`, then `async_write_ha_state()`
- `light.py:106 handle_event` — sets `_attr_is_on` from `data["sub_type"]`
- `camera.py:142 handle_event` — same shape for monitoring/streaming state

Polling is separate: `NetatmoDataHandler.async_fetch_data` (`coordinator.py:249`) calls the
`AsyncAccount.async_update_*` method for a publisher, which mutates the pyatmo model, then
`_notify_subscribers` invokes each entity's `async_update_callback()`, which **re-derives `_attr_*`
from the pyatmo object** (`entity.py` — entities hold `self.device`, typed `Room`/`Module`).

Two consequences:

1. **`NetatmoDataHandler` is not a `DataUpdateCoordinator`.** It is a bespoke class built on
   `async_track_time_interval` plus a `deque` queue of `NetatmoPublisher` entries. There is no
   `coordinator.data`, no `async_set_updated_data`, and no `async_request_refresh`.
2. **A lost-update race already exists, independent of pyatmo.** A poll that fetched *before* a
   webhook arrived but completes *after* it calls `_notify_subscribers`, which re-derives `_attr_*`
   from a pyatmo model that never saw the webhook — reverting the optimistic value.

Adopting `process_webhook` **narrows** that existing race rather than introducing one: the merge lands
in the pyatmo model, so re-derivation reproduces the webhook state instead of discarding it. The
remaining window is only until the next *fetch*, not the next *notify*.

---

## 1. API surface

```python
from pyatmo import LifecycleStatus, WebhookEvent, WebhookKind, WebhookResult

result: WebhookResult = await data_handler.account.process_webhook(payload)
```

`process_webhook` is available from `pyatmo` 9.8.0; webhook registration and listing through
`webhooks/v1` and `account.last_webhook_at` (§9) from 9.9.0. The HA revision this guide was read
against pinned `9.5.0`, so adopting this needs a manifest bump to 9.8.0, or 9.9.0 for §9.

### `WebhookResult`

| Field | Type | Meaning |
|---|---|---|
| `home_id` | `str \| None` | Resolved from top-level `home_id` or nested `home.id` |
| `event_type` | `str \| None` | `None` if absent or wrongly typed |
| `push_type` | `str \| None` | |
| `kind` | `WebhookKind` | Routing category |
| `touched_ids` | `list[str]` | Ids the merge actually wrote (empty if nothing changed) |
| `events` | `list[WebhookEvent]` | Built for every `kind`: one per event the payload carries. A `person` push yields one per entry of `persons`, or a single generic event with `person_id=None` when `persons` is missing, empty or unusable. A `device_event` with modules yields one per module, **even when no event type is present** (`event_type=None`). Empty only when the payload carries no module and no event type |
| `refresh_scope` | `frozenset[RefreshScope]` | Which poll to run: `TOPOLOGY`, `STATUS`, both, or empty |
| `needs_refresh` | `bool` (property) | `bool(refresh_scope)` — pyatmo asks for a reconciling poll. That can mean it could not merge, **or** that it merged and the change has effects the payload cannot carry (`therm_mode`). It is not a failure flag |
| `lifecycle` | `LifecycleStatus \| None` | Only for `kind is LIFECYCLE` |

### `WebhookKind` → action

Matrix produced by running each payload shape, not read off the code:

| `kind` | Trigger | `needs_refresh` | Your action |
|---|---|---|---|
| `STATE` | `set_point`, `cancel_set_point`, `setpoint_event`, `therm_mode`, `on`, `off`, `light_mode`; a `device_event` push with modules or a known energy event type | `therm_mode`: **always `STATUS`**, even though the merge succeeded. Others: `False`, unless the payload names a home, room or module that is not loaded (`TOPOLOGY`) — **for the `set_point` family this holds whenever any named room is not loaded, even if the other rooms merged**; `on`/`off` and `light_mode` name a single camera, which is either loaded (empty scope) or not (`TOPOLOGY`) | Model merged, with exceptions: camera modules in a `device_event` are skipped (no merge, no refresh). Notify subscribers **and** run any poll `refresh_scope` asks for |
| `EVENT` | 34 types (`person`, `movement`, `smoke`, `siren_sounding`, …); an unrecognised `device_event` type | `False` | Fire the bus event; no model change |
| `TOPOLOGY_DIRTY` | `schedule` (`TOPOLOGY` + `STATUS`), `topology_changed` push (`TOPOLOGY`) | **`True`** | `async_force_update(...)` |
| `LIFECYCLE` | `webhook_activation`, `webhook_deactivation`, `webhook_deletion`, `*-connection`, `*-disconnection`, and the bare `connection` / `disconnection` event types | see below | Track webhook state; force update on reconnect |
| `UNKNOWN` | anything unrecognised or malformed | `False` | Debug-log and drop |

| `push_type` | `lifecycle` | `needs_refresh` |
|---|---|---|
| `webhook_activation` | `ACTIVATION` | `False` |
| `webhook_deactivation` | `DEACTIVATION` | `False` |
| `webhook_deletion` | `DEACTIVATION` | `False` |
| `NACamera-connection`, `NOC-connection`, `NOC2-connection`, `NDB-connection`, `NPC-connection` | `CONNECTION` | **`True`** (`STATUS`) |
| `*-disconnection` | `DISCONNECTION` | `False` |

The bare `connection` and `disconnection` **event types** (with no matching `push_type`) are
LIFECYCLE too, and follow the same rows: connection requests `STATUS`, disconnection does not.

This maps **1:1 onto `NetatmoDataHandler.handle_event`** (`coordinator.py:235`), which already sets
`self._webhook = True/False` on activation/deactivation and calls `async_force_update(ACCOUNT)` for
`CAMERA_CONNECTION_WEBHOOKS`. `needs_refresh` is exactly that existing decision, expressed as data.

### `WebhookEvent`

`event_type`, `push_type`, `home_id`, `module_id`, `camera_id`, `device_id`, `room_id`, `mode`,
`boiler_status`, `person_id`, `person_name`, `is_known`, `face_url`, `sub_type`, `snapshot_url`,
`vignette_url`, `event_id`, `message`, `raw`.

Every scalar is `str | None` except `boiler_status` and `is_known` (`bool | None`), and is
guaranteed to have that type or be `None` — a wrongly-typed value from Netatmo is coerced to `None`
rather than passed through. A `person` push yields one event per person, or one generic event with `person_id=None` when `persons` is missing, empty or unusable. `raw` is the original
payload dict **by reference**, as an escape hatch for unmodelled fields.

`WebhookEvent` and `WebhookResult` are `frozen=True` but **not hashable** (`raw`, `touched_ids`,
`events` are mutable, so `hash()` raises `TypeError`). Compare by value; never use them
as dict keys or set members.

---

## 2. The hard constraint: answer Netatmo immediately

Netatmo deactivates an endpoint that does not respond promptly.

The current handler already respects this — dispatcher sends are synchronous callbacks and it awaits
no network I/O. **Keep it that way.** `process_webhook` is safe here: it performs no network I/O.
The only `await` inside it is the `device_event` module merge, which skips cameras precisely because
their `update()` does network I/O; `test_process_webhook_never_suspends` pins that an ordinary
event payload completes without suspending.

Do **not**, before returning:

- `await data_handler.async_fetch_data(...)` or any `account.async_update_*` call. `pyatmo.auth`
  retries HTTP 429 with backoff capped at 60 s; one rate-limited fetch can stall past Netatmo's
  tolerance and cost the webhook.
- Acquire a lock that a poll can hold across an HTTP request, for the same reason.

`async_force_update` is safe: it is a `@callback` that only sets `next_scan = time()` and rotates the
queue (`coordinator.py:229`). It does not perform I/O.

---

## 3. Suggested handler shape

```python
import pyatmo
from pyatmo import LifecycleStatus, RefreshScope, WebhookKind

from .coordinator import ACCOUNT, HOME


async def async_handle_webhook(
    hass: HomeAssistant, webhook_id: str, request: Request
) -> None:
    """Handle webhook callback. Must return promptly."""
    entry = next(
        (
            entry
            for entry in hass.config_entries.async_loaded_entries(DOMAIN)
            if entry.data.get(CONF_WEBHOOK_ID) == webhook_id
        ),
        None,
    )
    if entry is None:
        return
    data_handler = entry.runtime_data

    # Only a personal Netatmo OAuth application exposes its client secret.
    # Home Assistant Cloud Link does not expose Nabu Casa's signing secret.
    if data_handler.webhook_signing_secret is not None:
        if not pyatmo.verify_webhook_signature(
            await request.read(),
            data_handler.webhook_signing_secret,
            request.headers.get("X-Netatmo-secret"),
        ):
            return  # Reject before parsing or dispatching

    try:
        data = await request.json()
    except ValueError as err:
        _LOGGER.error("Error in data: %s", err)
        return

    # No I/O, never suspends: safe on the response path.
    result = await data_handler.account.process_webhook(data)

    if result.kind is WebhookKind.LIFECYCLE:
        data_handler.set_webhook_state(result.lifecycle)      # new helper

    if result.kind is WebhookKind.EVENT:
        for event in result.events:
            async_send_event(data_handler, event, data)

    # pyatmo merged into the model; make entities re-derive from it. Do this
    # even when a poll is also requested, e.g. `therm_mode` merges and asks
    # for STATUS.
    if result.touched_ids and result.home_id:
        data_handler.notify_home_subscribers(result.home_id)  # new helper

    # Dispatch on the scope instead of always forcing ACCOUNT. Adapt the
    # publisher names to your handler: TOPOLOGY re-reads the home topology
    # (/homesdata), STATUS re-reads the home state (/homestatus).
    if RefreshScope.TOPOLOGY in result.refresh_scope:
        data_handler.async_force_update(ACCOUNT)
    if RefreshScope.STATUS in result.refresh_scope and result.home_id:
        data_handler.async_force_update(f"{HOME}-{result.home_id}")
```

Two small helpers on `NetatmoDataHandler`:

```python
    @callback
    def set_webhook_state(self, lifecycle: LifecycleStatus | None) -> None:
        """Track webhook availability from a LIFECYCLE result."""
        # Pushes can arrive out of order; see §9 before trusting a True or False here.
        if lifecycle is LifecycleStatus.ACTIVATION:
            self._webhook = True
        elif lifecycle is LifecycleStatus.DEACTIVATION:
            self._webhook = False
        elif lifecycle is LifecycleStatus.CONNECTION:
            self.async_force_update(ACCOUNT)

    @callback
    def notify_home_subscribers(self, home_id: str) -> None:
        """Re-render entities for a home after an in-model merge."""
        signal_name = f"{HOME}-{home_id}"
        if signal_name in self.publisher:
            self._notify_subscribers(signal_name)
```

`f"{HOME}-{home_id}"` is the signal name convention entities already use — see
`climate.py:206`, `self._signal_name = f"{HOME}-{self.home.entity_id}"`.

---

## 4. What this replaces

The per-platform `handle_event` methods currently re-parse the raw payload to compute entity state.
With `process_webhook`, the model is already correct, so those methods collapse into the existing
`async_update_callback()` path.

| Today | With `process_webhook` |
|---|---|
| `climate.py:247-330` parses `home.rooms[].therm_setpoint_*` and sets three `_attr_*` fields | pyatmo merges the setpoint fields; `async_update_callback()` re-derives them |
| `light.py:106` sets `_attr_is_on` from `data["sub_type"]` | pyatmo sets `module.floodlight`; re-derive |
| `camera.py:142` sets monitoring/streaming state | pyatmo sets `module.monitoring`; re-derive |

Migrate one platform at a time — nothing forces a single cut-over, since dispatcher signals and
`process_webhook` can coexist during the transition.

**Keep the `schedule` handling in `climate.py:254-275` as it is.** It reads
`data_handler.schedules[...]`, which is integration state pyatmo knows nothing about. pyatmo only
reports `TOPOLOGY_DIRTY` / `needs_refresh` for that event.

**Keep the bus event.** `NETATMO_EVENT` with `{"type", "data", ATTR_DEVICE_ID}` is public API for user
automations and `device_trigger.py`. Source its fields from `WebhookEvent` if convenient, but keep
`"data"` as the raw payload — `event.raw` is exactly that dict, so nothing changes for consumers.

---

## 5. The residual staleness window

For `kind is STATE`, pyatmo merges rather than refetching — deliberate, given how hard the integration
already works to stay under the rate limit (`_rate_limit`, `poll_count`, `next_scan += 60` in
`coordinator.py:222`).

A poll that fetched **before** the webhook and completes after it will still overwrite the merge, then
`_notify_subscribers` re-renders the older values. Reproduced upstream: a room at
`therm_setpoint_mode == "away"` / `12` merges to `"manual"` / `25`, then a poll suspended mid-flight
completes and reverts it.

Self-healing — Netatmo is authoritative and already applied the change, so the next poll shows the
truth. Symptom is a setpoint that flicks back for up to one `HOME` interval (300 s ÷ interval factor).

Does **not** help:

- `async_set_updated_data` — **does not exist here**; `NetatmoDataHandler` is not a
  `DataUpdateCoordinator`. Even in an integration that had it, it cannot cancel a fetch already in
  flight, and these entities read pyatmo objects rather than `coordinator.data`.
- A lock inside pyatmo — it would have to wrap the fetch, putting the 429 backoff on the response
  path (§2).

**Does** help, and only you can do it since you own the handler: keep the response immediate, but
order the *merge* after any in-flight fetch. An `asyncio.Lock` held by both `async_fetch_data` and a
post-response merge task achieves it; because the lock is taken after the handler has returned,
blocking on it is harmless.

Given the failure is self-healing and the window already exists today, accepting it is defensible.
Adopting `process_webhook` makes it strictly better than the status quo either way.

---

## 6. Mapping `touched_ids`

`touched_ids` holds only ids pyatmo actually wrote — empty when the payload resolved to no known
entity, or when every value was rejected. The **namespace depends on `event_type`**:

| `event_type` | ids are |
|---|---|
| `set_point`, `cancel_set_point`, `setpoint_event` | room ids |
| `therm_mode` | the home id |
| `on`, `off`, `light_mode` | module ids |
| any `EVENT` kind | module / camera / device ids |

For this integration the simplest use is the one in §3 — ignore the individual ids and notify the
`f"{HOME}-{home_id}"` publisher, since `async_update_callback()` is cheap and already re-derives
everything from the model. Per-id targeting is only worth it if that proves too coarse.

Ids do not collide across namespaces (44 room, 194 module, 7 home ids across pyatmo's fixtures, zero
overlap), but branch on `event_type` rather than guessing from an id's shape — some module ids are
numeric, not MAC-formatted.

An empty `touched_ids` with `kind is STATE` is normal, not an error.

---

## 7. Cleanups this enables

- **`SUBEVENT_TYPE_MAP` is dead code.** `webhook.py:44` maps `"outdoor"` and `"therm_mode"` to `""`,
  so `data.get(SUBEVENT_TYPE_MAP[event_type], [])` is always `data.get("", [])` → `[]`, and the
  sub-event loop at `webhook.py:79` never executes. Confirmed by evaluating it. Presumably the value
  was once a real key. Delete it or restore the intended key.
- **Duplicated constants.** `CAMERA_CONNECTION_WEBHOOKS` (`const.py:214`) and the `EVENT_TYPE_*` /
  `WEBHOOK_*` families now exist upstream. Importing from pyatmo removes the risk of the two lists
  drifting when Netatmo adds a push type.
- **Classification logic.** pyatmo's `classify()` covers 7 STATE types, 34 EVENT types, `schedule`,
  the five `*-connection` push types and `*-disconnection`, so the per-platform
  `push_type`/`event_type` matching can be replaced by a `kind` check.

## 8. Gotchas

- **`camera_id` vs `device_id`.** pyatmo resolves a camera as `camera_id or device_id`. Real payloads
  have them equal; do not rely on both being present. Note `camera.py:152` already returns early when
  `camera_id` is missing — pyatmo behaves the same way, yielding empty `touched_ids`.
- **`connection` and `disconnection` are both LIFECYCLE, but only one refreshes.** A reconnect
  (`CONNECTION`) marks the camera reachable and sets `needs_refresh=True` (`STATUS`) because state
  may have changed while the camera was away; a disconnection (`DISCONNECTION`) marks it
  unreachable and needs no refresh. The asymmetry is intentional and matches what `handle_event`
  does today, which force-updates only on `CAMERA_CONNECTION_WEBHOOKS`.
- **`UNKNOWN` is not a failure.** Netatmo adds push types; unrecognised ones surface as `UNKNOWN` so
  the integration keeps working. Debug-log, do not warn per push.
- **Malformed input never raises.** A wrongly-typed scalar is treated as absent and logged at pyatmo's
  DEBUG level. If a payload seems ignored, enable `pyatmo` debug logging and look for
  `Discarding non-string value` / `Discarding non-numeric value`.
- **`raw` is shared.** `event.raw` is the same dict you passed in. Do not mutate it if you keep the
  event.
- **`async_force_update` needs a registered publisher.** It indexes `self.publisher[signal_name]` and
  will `KeyError` if nothing has subscribed to that signal yet. Guard as
  `notify_home_subscribers` does above.

## 9. Registering a webhook, and telling whether it works

### Authenticating incoming webhook requests

Netatmo signs the exact raw HTTP request body with HMAC-SHA256 using your
Netatmo developer application's client secret, and sends its lowercase
hexadecimal signature in the X-Netatmo-secret HTTP header. Verify the raw
bytes before decoding the JSON, altering the body, logging its contents,
or dispatching any events.

A consumer with the application secret can use this API:

```python
raw_body = await request.read()
signature = request.headers.get("X-Netatmo-secret")
if not pyatmo.verify_webhook_signature(raw_body, client_secret, signature):
    return  # Reject unverified events without dispatching them

payload = await request.json()
```

A valid signature does not prevent replay of the same request. Consumers
must handle duplicate deliveries idempotently or deduplicate where a
stable event identifier is available.

Use the application's client secret, not the Netatmo access or refresh
token. Home Assistant Cloud Link does not expose Nabu Casa's application
secret to Home Assistant, so that authentication option cannot use the
client-secret-based verifier directly. A personal OAuth application can
supply the secret through its application credentials.


Netatmo suspends delivery to an endpoint that answers slowly, and never tells you through the
API. A suspended endpoint still accepts `addwebhook` with a `200` and still appears in the
registration list, so neither registration success nor a listing proves anything is delivered.

**Registration is deduplicated on the URL value, not on the call** — measured against a live
account on 2026-08-14 through the legacy `api/addwebhook` / `api/dropwebhook`, and since
confirmed by Netatmo support, who state that calling `addwebhook` for an already registered URL
does not trigger another activation:

| call (legacy `api/*`) | result |
|---|---|
| `addwebhook` with the URL already registered | `{"status":"ok"}`, no activation push |
| `addwebhook` with a **different** URL | registration replaced silently, `webhook_activation` follows, no `dropwebhook` involved |
| `dropwebhook` then `addwebhook` | `webhook_activation` follows |

pyatmo no longer calls those endpoints; it registers through `webhooks/v1`.
An initial POST adds the webhook. If POST returns 409 WH009, pyatmo lists the
existing registration: an identical URL returns successfully without issuing
PUT or DELETE, while a different URL raises the conflict without replacing it. Use
`async_addwebhook(url, replace=True)` only when the caller explicitly owns the registration and intends
to replace the existing URL. It sends a single PUT, measured on 2026-12-02:

- a **different** URL registered: replaced; the old URL gets a `webhook_deletion`, the new URL
  a `webhook_activation`;
- the **same** URL registered: `200` and **no** activation, neither ~1 min after the previous
  activation nor after a 5 minute idle gap;
- nothing registered: `200`, the URL is registered and an activation follows.

`replace=True` therefore does not re-arm an unchanged URL. The call that does is
`async_dropwebhook()` followed by a plain `async_addwebhook(url)`: the drop produced a
`webhook_deletion` and the add a `webhook_activation`, both at once. An earlier observation
(2026-12-01) that a same-URL PUT produced a fresh activation was not reproduced.

**Drop and add only a registration you own.** Netatmo allows one webhook per application, and
the DELETE removes the application's existing URL, whoever registered it. Another client sharing
the application stops receiving events.

**Drop and add is not atomic.** If the add fails, times out or is interrupted, the drop has
already cleared the registration and the webhook may be absent; a timed-out or interrupted add
may also have been accepted with the response lost. If another client registers a **different**
URL in the gap, its URL stays registered and the add raises the 409. If it registers the
**same** URL, the add returns `WebhookRegistration.ALREADY_REGISTERED` without an error, so it
looks like success and does not show who registered it. After a failed or timed-out add, check
`async_list_webhooks()` before deciding: retry the add if the URL is absent, treat it as
registered if it is listed, otherwise surface the error. The 2026-12-02 run paused 10 s between
drop and add and saw no code 27.

**An activation is not prompt.** One measured run took ~31 s; Netatmo state that activations
currently still go through their **legacy delivery system** and were delayed by one to two
minutes in their own tests. Budget for tens of seconds to a couple of minutes, and never for a
fixed figure.

**Every event arrived twice.** In the 2026-12-02 runs Netatmo delivered each event a second
time, 11 to 37 s after the first and from a different source IP. A handler must tolerate
duplicates, as the replay note under *Authenticating incoming webhook requests* already requires.
Event types in these runs were inferred from payload size (71 bytes activation, 69 bytes
deletion) and the order of events, not from opened bodies, and all runs used one throwaway
application; whether older applications behave the same is unverified.

**Lifecycle pushes can also arrive out of order.** Tolerating duplicates does not give ordering.
In the 2026-12-02 drop-and-add run the deletion arrived at 13:19:57 and the activation at
13:20:07 (the add was 10 s after the drop), then the second copy of the deletion at 13:20:26,
after the activation. A handler that applies `webhook_activation`, `webhook_deletion` and
`webhook_deactivation` in arrival order, like `set_webhook_state()` in §3, ends with `False`
although the new URL is registered. The reverse, a delayed activation after a deletion leaving
`True` with nothing registered, was not observed but follows from the same unordered delivery.
Do not treat these pushes as an ordered state log, and do not discard one on timing alone: either
value can be stale. Reconcile with `async_list_webhooks()`: a URL that is not listed is gone,
whatever the last push said. The listing cannot confirm a `webhook_deactivation`, because it
shows registration, not delivery (a suspended endpoint stays listed). `webhook_deletion` and
`webhook_deactivation` both give `lifecycle` `DEACTIVATION`; `result.push_type` tells them apart.
The measured runs saw a delayed duplicate deletion, never a delayed deactivation.

**Do not build a liveness probe on activations.** A PUT to a different URL, or a drop followed
by an add, produces a new activation; a same-URL PUT did not (2026-12-02). Either way an
activation does not establish that subsequent device events will be delivered, and repeatedly
replacing or re-registering to elicit activations changes webhook delivery state unnecessarily.

What to use instead:

- `auth.async_list_webhooks()` reports which URLs are currently registered. It detects a
  webhook that was dropped, or overwritten by another client sharing the credentials. It does
  **not** reveal a suspension or a ban.
- `account.last_webhook_at` is set on every processed payload, including ones this library
  classifies as `UNKNOWN`. Delivery of anything proves the path works.

### Bans and suspensions

**There is no API to check ban status.** Only the developer portal at
<https://dev.netatmo.com/apps/> shows it. Netatmo describe two mechanisms:

- The **legacy ban is application-level** — it affects every webhook of the application, mainly
  topology and camera events. It triggers after **five consecutive delivery failures** and
  clears after **24 hours**, or immediately when unbanned by hand in the portal.
- The **new system uses a per-webhook-URL circuit breaker**, which can suspend deliveries for up
  to **10 minutes**.

For a consumer that means silence shorter than ~10 minutes may be nothing worse than a
circuit-breaker window, while silence lasting far longer points at the 24-hour application ban.
Neither is observable through the API, which is exactly why `async_list_webhooks` is documented
as proving registration and not delivery.

### The `webhooks/v1` endpoints

They exist alongside the legacy `api/addwebhook` and `api/dropwebhook`, and since 9.9.0 are the
only webhook endpoints pyatmo calls. They were measured on 2026-08-15:

| call | result |
|---|---|
| `GET webhooks/v1/` | `200`, `{"status", "time_server", "body": [{"url": …}]}` — entries carry **only a url, no id** |
| `POST webhooks/v1` with `{"url": …}` | `200` |
| `POST webhooks/v1` with one already registered | `409`, `{"code":"WH009","message":"webhook limit reached for this application"}` |
| `POST webhooks/v1` with the **same** URL again | `409`, same body (measured 2026-12-01) |
| `POST webhooks/v1` with a **different** URL | `409`, same body; the incumbent stays registered (measured 2026-12-01) |
| `PUT webhooks/v1` with an array containing one URL object | `200`, replaces the registration (2026-12-01) |
| `PUT webhooks/v1` with nothing registered | `200`, registers the URL; `webhook_activation` follows (measured 2026-12-02) |
| `PUT webhooks/v1` with the **same** URL registered | `200`, **no** `webhook_activation` (measured 2026-12-02) |
| `DELETE webhooks/v1`, then `POST` 10 s later | `webhook_deletion` at once, `webhook_activation` at once, no code 27 (measured 2026-12-02) |
| `DELETE webhooks/v1`, no body | `200`, the application's webhook is cleared |

The limit is **one webhook per application**, which is what the `409` means. A `POST` never replaces: it is refused when a webhook already
exists, regardless of its URL. An explicit PUT can replace it in one request.

Netatmo state that the webhook management endpoints **work for both delivery systems**: how a
webhook is registered says nothing about which system delivers it.

pyatmo uses POST for a new registration. On the documented 409 WH009
limit, `async_addwebhook(url)` performs a GET: when that returns only the
requested URL, it returns successfully without issuing PUT or DELETE;
when a different URL is registered, it raises the original conflict without
deleting or replacing it. A failed GET likewise prevents replacement.
Explicit replacement uses `async_addwebhook(url, replace=True)` to send one
PUT request with a single URL. No DELETE is required.
The call returns a `WebhookRegistration`: `REGISTERED` after the POST,
`ALREADY_REGISTERED` when the GET found the same URL (nothing changed, so no new
`webhook_activation`), or `REPLACED` after the PUT. `REPLACED` does not imply a new
`webhook_activation`: a PUT of the URL that is already registered sends none, and the
call cannot tell that case apart without a GET.

The default flow deliberately does not PUT after a matching GET. Without a
conditional replacement operation, a second client could take over between
GET and PUT and the PUT would overwrite its registration. Explicit replacement
is destructive by design and should be coordinated across clients.
`async_dropwebhook()` sends DELETE and `async_list_webhooks()` sends GET.
A failed or timed-out PUT leaves the resulting remote registration state
uncertain; check `async_list_webhooks()` before retrying.

**Open caveat:** it is not known whether `webhooks/v1` is provisioned for older Netatmo
applications. There is deliberately **no fallback** to the legacy endpoints; an `ApiError` with
status `403` or `404` whose message names `webhooks/v1` would be the signal that an application
lacks it.

### Failure shapes worth recognising

The `addwebhook` observations below carry the legacy `{"error":{"code":…}}` shape and were taken
through `api/addwebhook`; whether `webhooks/v1` answers the same cases the same way is unconfirmed.

**`addwebhook` validates the host at registration time.** A URL whose host does not resolve is
rejected with `400` and `{"error":{"code":21,"message":"Invalid url parameter"}}`. An
unreachable endpoint therefore cannot be registered at all, which is why a webhook that stops
working can only be produced by registering a working URL and then breaking it. Code 21 is a
generic invalid-parameter code — `/homestatus` answers a rejected home id with the same pair —
so this surfaces as a plain `ApiError` carrying `status == 400` and `code == 21`, never as
`InvalidHomeError`.

**Error codes are not always integers.** The `api/*` endpoints answer with integers (11, 21,
26), `webhooks/v1` with strings such as `"WH009"`. `ApiError.code` is typed `int | str | None`
and passes through whatever arrived; compare against the shape you expect.

**A request stopped by Netatmo's edge/WAF has no JSON at all.** The body is HTML, so it surfaces
as an `ApiError` carrying a status and `code is None`.

**Space registration calls out.** Four `addwebhook` calls in quick succession returned
`{"error":{"code":27,"message":"Service temporarily unavailable"}}`, which looks like a
per-endpoint rate limit rather than a real outage. Four rapid `POST webhooks/v1` calls made
while a webhook was already registered (measured 2026-12-01) did not return code 27, so the
throttling was not reproduced on that endpoint. Whether a rapid *first* registration still
provokes it is not measured.

## 10. Homes that cannot be polled

`/homesdata` lists homes that `/homestatus` refuses, in two different ways. Measured
against a live account on 2026-08-13, three of six homes could not be polled: one
returned `{"error":{"code":21,"message":"Invalid home_id"}}`, and two answered `200`
with no `body` at all. Both are reproducible on every poll.

Two ways to avoid spending calls on one:

- `Home.has_status` is `False` when a home carries no modules, which is what the
  unpollable homes have in common. Check it before scheduling a poll. Device
  category plays no part: `/homestatus` does report weather modules, so excluding
  them would hide a home that polls fine.
- `InvalidHomeError` is raised by `async_update_status` when the API rejects the home
  id it sent. It is deterministic -- the same id fails every time -- so stop polling
  that home rather than retrying it. It subclasses `ApiError`, so existing handlers
  still catch it. The underlying error code is generic (see §9), so only this call
  translates it; every other `ApiError` means something else.

`NoDeviceError`, raised for the empty-body case, is deliberately **not** a signal to
stop. It also covers an empty `homes` list and empty weather or air-care data, where
one odd response must not disable a working publisher.

The library deliberately does not skip the call itself. It has no scheduler, and a
silent no-op would hide the situation from every caller.
