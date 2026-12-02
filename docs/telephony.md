# Phone calls with Twilio (optional)

The agent already handles phone callers: it detects a SIP participant, switches to telephony-tuned noise cancellation, and reads the caller's number from caller ID so Asha can offer "shall I use the number you're calling from?". You only need to route a phone number into LiveKit.

Twilio's trial gives you a free number and credit; calls on a trial account play a short Twilio notice first.

## 1. Buy a number and create a SIP trunk in Twilio

1. In the [Twilio console](https://console.twilio.com), get a phone number with voice capability (**Phone Numbers > Buy a number**).
2. Go to **Elastic SIP Trunking > Trunks > Create new SIP Trunk**, name it `clinic-voice-agent`.
3. In the trunk's **Origination** section, add an origination URI: your LiveKit project's SIP URI followed by `;transport=tcp`, for example `sip:xxxxxxxx.sip.livekit.cloud;transport=tcp`. Find the SIP URI in the LiveKit Cloud dashboard under **Settings > Project > SIP URI**.
4. In the trunk's **Numbers** section, attach your Twilio number.

## 2. Tell LiveKit to accept calls and dispatch the agent

Install the [LiveKit CLI](https://docs.livekit.io/home/cli/) and log in (`lk cloud auth`). Then, from this repo:

```bash
lk sip inbound create docs/sip/inbound-trunk.json      # edit the phone number inside first
lk sip dispatch create docs/sip/dispatch-rule.json
```

`inbound-trunk.json` lists the Twilio number that may call in. `dispatch-rule.json` puts each caller in their own room (`call-<number>-<random>`) and dispatches the `clinic-receptionist` agent (the `AGENT_NAME` in `.env`).

## 3. Call it

Keep `./scripts/dev.sh` (or at least the API and `python -m voice_agent dev`) running, and call your Twilio number. The call appears on the dashboard with channel `phone`.

Notes:
- Phone audio is 8 kHz, so recognition is slightly less accurate than the browser. The agent reads numbers back for confirmation.
- The caller's number is used only to look up their own bookings, and it is redacted from logs and stored transcripts.
- For production, run the agent with `python -m voice_agent start` on a server close to your LiveKit region.
