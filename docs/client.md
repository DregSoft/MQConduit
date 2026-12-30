# Build your own client

This page is for programmers who want their own software to talk to MQConduit. If you use Companion, QLab or TouchOSC, see [Connecting](connecting.md) instead.

The addresses are listed in [Actions](actions.md).

## HTTP API

The API listens on port 34523 by default, on localhost only unless network access is allowed. HTTP traffic is not encrypted; use a trusted network or a TLS-terminating reverse proxy when the contents need protection.

- `POST /` with `{"address": "/app/Safari/activate", "args": []}` runs an action, using the same addresses as OSC. The response includes `executed`. An action that is not already allowed is not run at once; see [Replies](#replies) for the 202, 403 and 429 replies. For `/app/<name>/activate` and `/app/<name>/quit` on macOS and Windows it also waits up to 4 seconds for the app to reach the requested state and returns `app`, `running`, and `confirmed`.
- `GET /status` returns `version`, `mqtt_enabled`, `mqtt_connected`, `osc_enabled`, `api_enabled`, `permission_mode` (`ask`, `allow` or `block`), `held` (how many actions are waiting for an answer) and `last_action`. The last action is cleared 10 seconds after its last change; a held action stays until it is answered (at most about 35 seconds).
- `GET /status?app=Safari&app=Spotify` also returns an `apps` object with each app's running state (macOS and Windows; `null` elsewhere).

### Replies

API replies for an action that is not already allowed, with typed text in `address` hidden and `executed` always `false`:

- `202` `{"status": "held", "executed": false, "address": "..."}` is waiting for an answer. It may run within 30 seconds, or be dropped. It does not mean the action ran.
- `403` `{"status": "blocked", ...}` was blocked by a rule or by Block and log mode.
- `429` `{"status": "busy", ...}`: too many are waiting (5 in all, 3 from one sender), so it was dropped.

After a 202, `GET /status` shows `last_action.state` as `held`, then `allowed` (with `executed` `true` once it has run), `blocked`, `dropped` or `error`.

Typed text (`/string` and `/app/<name>/string`) shows as `[hidden]` in `address`.

## OSC

OSC listens on UDP port 8000 by default. Send the action as the OSC address. OSC has no reply for held actions.

The OSC listener replies to `/ping` with `/pong`, sent back to the sender's address and port. Clients can use this to confirm the listener is running, since UDP has no connection state. When an OSC password is set, `/ping` needs it like any other action. UDP replies are not authenticated and can be lost or spoofed.

Instead of signing, a client can send `/connect` with the OSC password as its one string argument. MQConduit replies `/connect ok`, then accepts unsigned packets from that sender's address until it has been idle for an hour or the password changes. Five wrong passwords from one address lock `/connect` out for a minute. This sends the password unencrypted and trusts the source address, which can be spoofed.

## MQTT

Publish the action as the payload, to a topic with the target computer's hostname. When something is asked about, held, blocked or dropped, a line such as `Held: key from OSC:192.0.2.20` is published to the `return` topic. MQTT uses the broker's username and password; it has no signing.

## Signing

Signing is only needed when an API or OSC password is set. The password itself is never sent. Clients open a session, then sign each request with a counter. Signing does not depend on the clocks of either machine.

Signatures prove who sent a request and that it wasn't changed or repeated. They do not encrypt it.

### Signing HTTP requests

1. **Open a session.** Send `POST /session` with `{"client_nonce": "<16 random bytes as 32 lowercase hex characters>"}`. The reply contains `session` and `server_nonce`. If no API password is set, the reply is `{"auth": false}` and requests need no signature.
2. **Derive the session key.** Compute HMAC-SHA256 with the API password as the key over this UTF-8 message. Here `session` is the literal word, not the session id. Use the raw 32-byte result as the key in the next step.

   ```text
   session\nclient_nonce\nserver_nonce
   ```

3. **Sign each request.** Pick a counter that is higher than any used before in this session, starting at 1. Hash the exact HTTP body bytes with SHA-256, using the hash of an empty body for GET requests. Sign this UTF-8 message with the session key using HMAC-SHA256:

   ```text
   session-id\ncounter\nMETHOD\npath-and-query\nsha256-body-hex
   ```

4. **Send these headers** with the request:

   | Header | Value |
   |---|---|
   | `X-MQConduit-Session` | The session id |
   | `X-MQConduit-Counter` | The counter, in decimal |
   | `X-MQConduit-Signature` | The signature, in lowercase hex |

The API does not accept passwords in Bearer authorization or JSON bodies.

### Signing OSC actions

1. **Open a session.** Send `/session` with one string argument, a 16-byte random nonce encoded as 32 lowercase hex characters. MQConduit replies with `/session` and three string arguments: your nonce, the session id, and the server nonce. If no OSC password is set, the reply carries only your nonce and packets need no signature.
2. **Derive the session key** as for the HTTP API, with the OSC password as the key.
3. **Sign each action.** Sign this message with the session key:

   ```text
   session-id\ncounter\nOSC\naddress\nsha256-empty-body-hex
   ```

4. **Send three string arguments** with the action: the session id, the decimal counter, and the lowercase hex signature.

A signed `/ping` gets a `/pong` that echoes the counter as a string argument.

Clients written for the earlier timestamp-based signing must be updated.

### Counters and sessions

Each counter can be used only once. Counters may arrive out of order as long as they are within 64 of the highest one received.

Sessions are held in memory. They are lost when MQConduit restarts, when the password changes, or after an hour without use.

### When a request is rejected

The HTTP API returns 401 with a `reason`. OSC sends `/auth-error` with the reason as one string argument.

| Reason | Meaning |
|---|---|
| `session` | The session is unknown. Open a new one and retry. |
| `signature` | The password is wrong or the request was altered. |
| `replay` | The counter was already used. |
