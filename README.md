# VoiceOps Khata 🎙️📒

**A voice-first, agentic credit ledger (udhaar khata) for India's kirana shops, built on Gemini Live.**

The shop owner just talks, in Tamil, Hindi, English or any mix of them, and the agent handles the bookkeeping:

> 🗣️ *"Ramesh ko paanch kilo… nahi nahi, teen kilo chawal udhaar"*
> 🤖 *"Ramesh ko 3 kilo chawal udhaar, total ₹180. Theek hai?"*
> 🗣️ *"Kar do"* → ✅ saved → 💬 receipt to Ramesh in Hinglish

## What it does

- 🗣️ **Talk naturally:** Tamil, Hindi, English and code-mixed speech, with mid-sentence corrections
- 🔎 **Never guesses:** customers, prices, stock and balances always come from the shop's data
- ✅ **Confirms before saving:** reads back the exact total and saves only after a clear "haan / aamaa / kar do"
- 🔒 **Owner stays in control:** entries over a customer's credit limit wait for approval on a PIN-protected dashboard
- 📊 **Status by voice:** "Murugan ka status kya hai?" → pending, approved or rejected, with times
- 💬 **Receipts in the customer's language** (WhatsApp delivery is simulated in this prototype)

## Demo flow

1. **Normal entry:** *"Ramesh ko teen kilo chawal udhaar"* → draft **3 kg Rice = ₹180** → *"kar do"* → saved, with a Hinglish receipt
2. **Correction:** *"Priya-ku rendu kilo arisi… illa illa, oru kilo kadan"* → **1 kg Rice = ₹60** → *"pannalaam"* → saved, with a Tamil receipt
3. **Over the limit → owner approval:**

```mermaid
sequenceDiagram
    participant O as Owner (voice)
    participant G as Gemini Live
    participant T as Tools + Firestore
    participant D as Owner dashboard
    O->>G: "Murugan-ku moonu kilo paruppu kadan"
    G->>T: prepare_entry
    T-->>G: over credit limit, pending approval
    G-->>O: "Over the limit, waiting for owner approval"
    D->>T: Approve
    T-->>D: saved, Tamil receipt created
    O->>G: "Murugan nilaimai enna?"
    G->>T: check_status
    G-->>O: "Approved and saved"
```

## How Gemini is used

- **Gemini Live API (native audio)** on Vertex AI for real-time, two-way speech
- **Function calling** with 8 shop tools: lookup, stock check, prepare, confirm, cancel, undo, reverse, status
- **Multilingual understanding** of code-mixed Tamil, Hindi and English, including shop words like *udhaar / kadan / jama*
- **Barge-in, activity detection and live transcription**

## Architecture

```mermaid
flowchart LR
    Mic["Browser mic"] -- WebSocket --> API["FastAPI on Cloud Run"]
    API -- "Live API session" --> Gemini["Gemini Live<br/>(Vertex AI)"]
    Gemini -- "tool calls" --> Tools["Shop tools"]
    Tools --> FS[("Firestore")]
    Dash["Owner dashboard"] -- "approve / reject" --> API
```

## Tech stack

Gemini Live API (Vertex AI) · FastAPI + WebSockets (Python) · Cloud Firestore · Cloud Run · Secret Manager · vanilla JS (Web Audio API)

> All customers, phone numbers and amounts in the demo data are made up.

