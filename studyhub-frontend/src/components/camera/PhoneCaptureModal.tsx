import { useEffect, useEffectEvent, useRef, useState } from "react"
import { PhoneQrDialog, PhoneQrLink } from "@/components/layout/PhoneQrDialog"
import { Button } from "@/components/ui/button"
import { api, ApiError, describeError, type PhoneBridgeSession } from "@/lib/api"

interface PhoneCaptureModalProps {
  open: boolean
  onClose: () => void
  maxItems: number
  label?: string
  onReceivePhotos: (newPhotos: string[]) => void
}

export function PhoneCaptureModal({ open, onClose, maxItems, label, onReceivePhotos }: PhoneCaptureModalProps) {
  return (
    <PhoneQrDialog
      open={open}
      onClose={onClose}
      title="Scatta dal telefono"
      description="Inquadra il QR Code con il telefono per inviare le pagine a questo PC."
    >
      {open && <PhoneCaptureSession maxItems={maxItems} label={label} onReceivePhotos={onReceivePhotos} onClose={onClose} />}
    </PhoneQrDialog>
  )
}

function PhoneCaptureSession({ maxItems, label, onReceivePhotos, onClose }: Omit<PhoneCaptureModalProps, "open">) {
  const [attempt, setAttempt] = useState(0)
  const [session, setSession] = useState<PhoneBridgeSession>()
  const [error, setError] = useState<string>()
  const [received, setReceived] = useState(0)
  const after = useRef(0)
  const receivedTotal = useRef(0)
  const reportPhotos = useEffectEvent(onReceivePhotos)
  const complete = received >= maxItems

  useEffect(() => {
    let active = true
    let bridgeId: string | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    after.current = 0

    const closeSession = (id: string) => {
      void api.deletePhoneBridgeSession(id).catch((err: unknown) => {
        if (!(err instanceof ApiError && err.status === 404)) console.warn("Impossibile chiudere la sessione foto dal telefono.")
      })
    }

    const poll = async (id: string) => {
      try {
        const result = await api.pollPhoneBridgeSession(id, after.current)
        if (!active) return
        after.current = result.total
        if (result.items.length) {
          receivedTotal.current += result.items.length
          setReceived(receivedTotal.current)
          reportPhotos(result.items)
        }
        if (receivedTotal.current >= maxItems) return
        if (result.expires_in <= 0) setError("Il QR Code è scaduto. Rigeneralo per continuare.")
        else timer = setTimeout(() => void poll(id), 1500)
      } catch (err) {
        if (active) setError(err instanceof ApiError && err.status === 404
          ? "Il QR Code è scaduto. Rigeneralo per continuare."
          : `Ricezione dal telefono interrotta. ${describeError(err)}`)
      }
    }

    void api.createPhoneBridgeSession(maxItems - receivedTotal.current, label)
      .then((created) => {
        if (!active) {
          closeSession(created.bridge_id)
          return
        }
        bridgeId = created.bridge_id
        setSession(created)
        if (created.urls.some(({ kind }) => kind === "tailscale")) {
          timer = setTimeout(() => void poll(created.bridge_id), 1500)
        }
      })
      .catch((err) => { if (active) setError(`Impossibile avviare la ricezione dal telefono. ${describeError(err)}`) })

    return () => {
      active = false
      clearTimeout(timer)
      if (bridgeId) closeSession(bridgeId)
    }
  }, [attempt, label, maxItems])

  const regenerate = () => {
    setSession(undefined)
    setError(undefined)
    setAttempt((value) => value + 1)
  }

  return (
    <>
      {error && <p role="alert" className="text-sm text-error-600">{error}</p>}
      {!complete && !error && (session
        ? <PhoneQrLink urls={session.urls} />
        : <p role="status" className="text-sm text-muted-foreground">Preparazione del collegamento…</p>)}
      <p role="status" className="text-sm font-medium">Ricevute {received} / {maxItems} pagine{received > 0 ? " ✓" : ""}</p>
      <div className="flex flex-wrap justify-end gap-2">
        {!complete && <Button type="button" variant="outline" onClick={regenerate} disabled={!session && !error}>Rigenera QR</Button>}
        {(complete || received > 0) && <Button type="button" onClick={onClose}>Usa le pagine</Button>}
      </div>
    </>
  )
}
