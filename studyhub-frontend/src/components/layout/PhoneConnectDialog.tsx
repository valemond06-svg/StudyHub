import { useEffect, useState } from "react"
import { PhoneQrDialog, PhoneQrLink } from "@/components/layout/PhoneQrDialog"
import { Button } from "@/components/ui/button"
import { api, describeError, type PhoneLoginCode } from "@/lib/api"

export function PhoneConnectDialog({ open, onClose, nextPath }: {
  open: boolean
  onClose: () => void
  nextPath?: string
}) {
  const [attempt, setAttempt] = useState(0)
  const path = nextPath || "/"

  return (
    <PhoneQrDialog
      open={open}
      onClose={onClose}
      title="Collega telefono"
      description="Inquadra il QR Code sul telefono per aprire StudyHub. Il link è monouso e vale 5 minuti."
    >
      {open && (
        <>
          <PhoneLoginLink key={`${attempt}:${path}`} path={path} />
          <div className="flex justify-end">
            <Button type="button" variant="outline" onClick={() => setAttempt((value) => value + 1)}>Genera nuovo QR</Button>
          </div>
        </>
      )}
    </PhoneQrDialog>
  )
}

function PhoneLoginLink({ path }: { path: string }) {
  const [code, setCode] = useState<PhoneLoginCode>()
  const [error, setError] = useState<string>()

  useEffect(() => {
    let active = true
    let expiry: ReturnType<typeof setTimeout> | undefined
    void api.createPhoneLoginCode(path)
      .then((result) => {
        if (!active) return
        setCode(result)
        expiry = setTimeout(() => {
          setError("Il QR Code è scaduto. Generane uno nuovo per collegare il telefono.")
        }, result.expires_in * 1000)
      })
      .catch((err) => { if (active) setError(`Impossibile creare il link di collegamento. ${describeError(err)}`) })
    return () => { active = false; clearTimeout(expiry) }
  }, [path])

  if (error) return <p role="alert" className="text-sm text-error-600">{error}</p>
  if (code) return <PhoneQrLink urls={code.urls} />
  return <p role="status" className="text-sm text-muted-foreground">Preparazione del collegamento…</p>
}
