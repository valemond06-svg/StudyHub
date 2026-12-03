import { useEffect, useRef, useState, type ReactNode } from "react"
import * as Dialog from "@radix-ui/react-dialog"
import { Copy, X } from "lucide-react"
import QRCode from "qrcode"
import { Button } from "@/components/ui/button"
import type { PhoneBridgeUrl } from "@/lib/api"

export function PhoneQrDialog({ open, onClose, title, description, children }: {
  open: boolean
  onClose: () => void
  title: string
  description: string
  children: ReactNode
}) {
  const previousFocus = useRef<HTMLElement | null>(null)

  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!next) onClose() }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-[300] bg-black/60" />
        <Dialog.Content
          className="fixed left-1/2 top-1/2 z-[301] max-h-[90dvh] w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-4 overflow-y-auto rounded-2xl border border-neutral-200 bg-white p-5 text-neutral-950 shadow-xl dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-50"
          onOpenAutoFocus={() => { previousFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null }}
          onCloseAutoFocus={(event) => {
            if (!previousFocus.current?.isConnected) return
            event.preventDefault()
            previousFocus.current.focus()
          }}
        >
          <div className="flex items-start justify-between gap-3">
            <div className="space-y-1">
              <Dialog.Title className="text-lg font-semibold">{title}</Dialog.Title>
              <Dialog.Description className="text-sm text-neutral-600 dark:text-neutral-400">{description}</Dialog.Description>
            </div>
            <Dialog.Close asChild>
              <Button type="button" variant="ghost" size="icon" aria-label="Chiudi" className="shrink-0"><X className="h-4 w-4" /></Button>
            </Dialog.Close>
          </div>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

export function PhoneQrLink({ urls }: { urls: PhoneBridgeUrl[] }) {
  const [selected, setSelected] = useState(0)
  const tailscaleUrls = urls.filter(({ kind }) => kind === "tailscale")
  const link = tailscaleUrls[selected] ?? tailscaleUrls[0]

  if (!link) return <p role="alert" className="text-sm text-error-600">Attiva Tailscale su PC e telefono</p>

  return (
    <div className="space-y-3">
      {tailscaleUrls.length > 1 && (
        <label className="block space-y-1 text-sm">
          <span>Connessione</span>
          <select
            className="w-full rounded-md border border-neutral-200 bg-white px-2 py-1.5 dark:border-neutral-700 dark:bg-neutral-950"
            value={selected}
            onChange={(event) => setSelected(Number(event.target.value))}
          >
            {tailscaleUrls.map(({ label, url }, index) => <option key={url} value={index}>{label} ({new URL(url).hostname})</option>)}
          </select>
        </label>
      )}
      <PhoneQrCode key={link.url} url={link.url} />
    </div>
  )
}

function PhoneQrCode({ url }: { url: string }) {
  const [qr, setQr] = useState<string>()
  const [qrError, setQrError] = useState(false)
  const [copyStatus, setCopyStatus] = useState<"copied" | "manual">()
  const linkInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    let active = true
    void QRCode.toDataURL(url, { width: 240, margin: 1 })
      .then((dataUrl) => { if (active) setQr(dataUrl) })
      .catch(() => { if (active) setQrError(true) })
    return () => { active = false }
  }, [url])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(url)
      setCopyStatus("copied")
    } catch {
      const input = linkInput.current
      if (!input) return
      input.focus()
      input.select()
      setCopyStatus(document.execCommand?.("copy") ? "copied" : "manual")
    }
  }

  return (
    <div className="space-y-3">
      {qrError
        ? <p role="alert" className="text-sm text-error-600">Impossibile generare il QR Code. Puoi usare il link qui sotto.</p>
        : qr
          ? <img src={qr} alt="QR Code per il telefono" width={240} height={240} className="mx-auto max-w-full rounded-lg" />
          : <p role="status" className="text-sm text-neutral-600 dark:text-neutral-400">Generazione del QR Code…</p>}
      <div className="flex flex-wrap gap-2">
        <input ref={linkInput} type="text" readOnly value={url} aria-label="Link per il telefono" className="min-w-0 flex-1 rounded-md border border-neutral-200 bg-white px-2 py-1 text-sm dark:border-neutral-700 dark:bg-neutral-950" />
        <Button type="button" variant="outline" size="sm" onClick={() => void copy()} className="gap-1.5">
          <Copy className="h-4 w-4" /><span aria-live="polite">{copyStatus === "copied" ? "Copiato ✓" : "Copia link"}</span>
        </Button>
      </div>
      {copyStatus === "manual" && <p role="status" className="text-sm text-neutral-600 dark:text-neutral-400">Link selezionato. Premi Ctrl+C o ⌘C per copiarlo.</p>}
    </div>
  )
}
