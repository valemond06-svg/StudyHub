import { useState } from "react"
import { afterEach, beforeEach, describe, it, expect, vi } from "vitest"
import { act, createEvent, render, screen, fireEvent } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import QRCode from "qrcode"
import { PhotoUpload } from "./PhotoUpload"
import { compressImage } from "./compress-image"
import { QuestionCard } from "@/components/studio/QuestionCard"
import { api } from "@/lib/api"
import { normalizeSession } from "@/lib/study-session"

vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>()
  return {
    ...actual,
    api: {
      ...actual.api,
      renderPdfPages: vi.fn(),
      createPhoneBridgeSession: vi.fn(),
      pollPhoneBridgeSession: vi.fn(),
      deletePhoneBridgeSession: vi.fn(),
    },
  }
})

vi.mock("qrcode", () => ({ default: { toDataURL: vi.fn() } }))

const page1 = "data:image/jpeg;base64,YQ=="
const page2 = "data:image/jpeg;base64,Yg=="
const pdf = () => new File(["%PDF-1.7"], "esercizio.PDF", { type: "application/octet-stream" })

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(QRCode.toDataURL).mockResolvedValue(page1 as never)
  vi.mocked(api.renderPdfPages).mockResolvedValue({ pages: [page1], total_pages: 1, truncated: false })
  vi.mocked(api.createPhoneBridgeSession).mockResolvedValue({
    bridge_id: "bridge",
    expires_in: 900,
    max_items: 2,
    urls: [{ kind: "tailscale", label: "Tailscale", url: "http://100.64.1.2:8765/scatta/bridge/test" }],
  })
  vi.mocked(api.deletePhoneBridgeSession).mockResolvedValue({ ok: true })
})

afterEach(() => vi.useRealTimers())

describe("PhotoUpload Component & compressImage", () => {
  it("compressImage rejects non-image files", async () => {
    const textFile = new File(["test data"], "test.txt", { type: "text/plain" })
    await expect(compressImage(textFile)).rejects.toThrow("non è un'immagine valida")
  })

  it("renders PhotoUpload with label and upload triggers", () => {
    const onPhotosChange = vi.fn()
    render(
      <PhotoUpload
        photos={[]}
        onPhotosChange={onPhotosChange}
        maxPhotos={4}
        label="Foto Quaderno"
      />
    )

    expect(screen.getByText("Foto Quaderno")).toBeDefined()
    expect(screen.getByText("(0/4)")).toBeDefined()
    expect(screen.getByText("Scatta")).toBeDefined()
    expect(screen.getByRole("button", { name: "Carica foto o PDF" })).toBeDefined()
    expect(screen.getByRole("button", { name: "Dal telefono" })).toBeDefined()
  })

  it("importa le pagine del PDF nello spazio residuo e avvisa se è troncato", async () => {
    const change = vi.fn()
    const added = vi.fn()
    vi.mocked(api.renderPdfPages).mockResolvedValue({ pages: [page2], total_pages: 3, truncated: true })
    const { container } = render(<PhotoUpload photos={[page1]} onPhotosChange={change} maxPhotos={2} onPhotoAdded={added} />)
    const input = container.querySelector<HTMLInputElement>('input[accept="image/*,application/pdf,.pdf"]')!
    fireEvent.change(input, { target: { files: [pdf()] } })

    expect(await screen.findByText(/contiene 3 pagine\. Escluse 2 pagine in coda/)).toBeDefined()
    expect(api.renderPdfPages).toHaveBeenCalledWith(expect.stringMatching(/^data:application\/pdf;base64,/), 1)
    expect(change).toHaveBeenCalledWith([page1, page2])
    expect(added).toHaveBeenCalledExactlyOnceWith(page2)
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("importa un PDF incollato e lascia passare l'incolla di testo", async () => {
    const change = vi.fn()
    render(<><textarea aria-label="Appunti" /><PhotoUpload photos={[]} onPhotosChange={change} /></>)
    const notes = screen.getByRole("textbox", { name: "Appunti" })
    const textPaste = createEvent.paste(notes, { clipboardData: { files: [], getData: () => "appunti" } })
    fireEvent(notes, textPaste)
    expect(textPaste.defaultPrevented).toBe(false)
    expect(api.renderPdfPages).not.toHaveBeenCalled()

    const filePaste = createEvent.paste(notes, { clipboardData: { files: [pdf()] } })
    fireEvent(notes, filePaste)
    expect(filePaste.defaultPrevented).toBe(true)
    expect(await screen.findByText("Elaborazione in corso...")).toBeDefined()
    await screen.findByRole("button", { name: "Carica foto o PDF" })
    expect(change).toHaveBeenCalledWith([page1])
  })

  it("evidenzia la zona di drop e importa il PDF trascinato", async () => {
    const change = vi.fn()
    const { container } = render(<PhotoUpload photos={[]} onPhotosChange={change} />)
    const zone = container.firstElementChild!
    const dataTransfer = { files: [pdf()], types: ["Files"] }
    fireEvent.dragOver(zone, { dataTransfer })
    expect(zone.classList.contains("ring-accent-500")).toBe(true)
    fireEvent.dragLeave(zone)
    expect(zone.classList.contains("ring-accent-500")).toBe(false)
    fireEvent.drop(zone, { dataTransfer })
    await screen.findByRole("button", { name: "Carica foto o PDF" })
    expect(change).toHaveBeenCalledWith([page1])
  })

  it("riceve le pagine dal telefono con un cursore e chiude la sessione", async () => {
    vi.useFakeTimers()
    vi.mocked(api.pollPhoneBridgeSession)
      .mockResolvedValueOnce({ items: [page1], total: 1, max_items: 2, expires_in: 899 })
      .mockResolvedValueOnce({ items: [page2], total: 2, max_items: 2, expires_in: 897 })
    const added = vi.fn()
    function Upload() {
      const [photos, setPhotos] = useState<string[]>([])
      return <PhotoUpload photos={photos} onPhotosChange={setPhotos} maxPhotos={2} label="Esercizio" onPhotoAdded={added} />
    }
    render(<Upload />)
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Dal telefono" })) })
    expect(screen.getByRole("dialog", { name: "Scatta dal telefono" })).toBeDefined()
    expect(screen.getByAltText("QR Code per il telefono")).toBeDefined()
    expect(api.createPhoneBridgeSession).toHaveBeenCalledExactlyOnceWith(2, "Esercizio")

    await act(async () => { await vi.advanceTimersByTimeAsync(1500) })
    expect(api.pollPhoneBridgeSession).toHaveBeenNthCalledWith(1, "bridge", 0)
    expect(screen.getByText("Ricevute 1 / 2 pagine ✓")).toBeDefined()
    await act(async () => { await vi.advanceTimersByTimeAsync(1500) })
    expect(api.pollPhoneBridgeSession).toHaveBeenNthCalledWith(2, "bridge", 1)
    expect(screen.getByText("Ricevute 2 / 2 pagine ✓")).toBeDefined()
    await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    expect(api.pollPhoneBridgeSession).toHaveBeenCalledTimes(2)
    expect(added.mock.calls).toEqual([[page1], [page2]])

    fireEvent.click(screen.getByRole("button", { name: "Usa le pagine" }))
    expect(api.deletePhoneBridgeSession).toHaveBeenCalledExactlyOnceWith("bridge")
    expect(screen.getByAltText("Miniatura pagina 2").getAttribute("src")).toBe(page2)
  })

  it("elimina anche una sessione ricevuta dopo la chiusura del dialogo", async () => {
    let finishCreate!: (session: Awaited<ReturnType<typeof api.createPhoneBridgeSession>>) => void
    vi.mocked(api.createPhoneBridgeSession).mockImplementationOnce(() => new Promise((resolve) => { finishCreate = resolve }))
    render(<PhotoUpload photos={[]} onPhotosChange={vi.fn()} />)
    fireEvent.click(screen.getByRole("button", { name: "Dal telefono" }))
    fireEvent.click(screen.getByRole("button", { name: "Chiudi" }))
    await act(async () => finishCreate({ bridge_id: "late", max_items: 6, expires_in: 900, urls: [] }))
    expect(api.deletePhoneBridgeSession).toHaveBeenCalledExactlyOnceWith("late")
  })

  it("renders thumbnails, allows removal, and triggers onPhotosChange", () => {
    const onPhotosChange = vi.fn()
    const mockPhotos = ["data:image/jpeg;base64,photo1", "data:image/jpeg;base64,photo2"]

    render(
      <PhotoUpload
        photos={mockPhotos}
        onPhotosChange={onPhotosChange}
        maxPhotos={4}
      />
    )

    expect(screen.getByText("#1")).toBeDefined()
    expect(screen.getByText("#2")).toBeDefined()

    // Find remove button for first photo
    const removeButtons = screen.getAllByTitle("Rimuovi foto")
    expect(removeButtons.length).toBe(2)

    fireEvent.click(removeButtons[0])
    expect(onPhotosChange).toHaveBeenCalledWith(["data:image/jpeg;base64,photo2"])
  })

  it("opens fullscreen lightbox on thumbnail click and closes on close button", () => {
    const onPhotosChange = vi.fn()
    const mockPhotos = ["data:image/jpeg;base64,photo1", "data:image/jpeg;base64,photo2"]

    render(
      <PhotoUpload
        photos={mockPhotos}
        onPhotosChange={onPhotosChange}
      />
    )

    // Click on first thumbnail
    const img1 = screen.getByAltText("Miniatura pagina 1")
    fireEvent.click(img1)

    // Modal should be open
    expect(screen.getByRole("dialog")).toBeDefined()
    expect(screen.getByText("Foto 1 di 2")).toBeDefined()

    // Click close button
    const closeBtn = screen.getByLabelText("Chiudi visualizzatore")
    fireEvent.click(closeBtn)

    // Modal should be closed
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("navigates in lightbox using next and previous buttons", () => {
    const onPhotosChange = vi.fn()
    const mockPhotos = ["data:image/jpeg;base64,photo1", "data:image/jpeg;base64,photo2"]

    render(
      <PhotoUpload
        photos={mockPhotos}
        onPhotosChange={onPhotosChange}
      />
    )

    const img1 = screen.getByAltText("Miniatura pagina 1")
    fireEvent.click(img1)

    expect(screen.getByText("Foto 1 di 2")).toBeDefined()

    // Next
    const nextBtn = screen.getByLabelText("Foto successiva")
    fireEvent.click(nextBtn)
    expect(screen.getByText("Foto 2 di 2")).toBeDefined()

    // Prev
    const prevBtn = screen.getByLabelText("Foto precedente")
    fireEvent.click(prevBtn)
    expect(screen.getByText("Foto 1 di 2")).toBeDefined()
  })
})

describe("Allegati di una risposta aperta", () => {
  function renderQuestion() {
    const entry = normalizeSession({ entries: [{
      t: "domanda", item: 1, question: { id: 1, kind: "aperta", prompt_md: "Mostra i passaggi" },
    }] }).entries[0]
    return render(
      <MemoryRouter>
        <QuestionCard entry={entry} courseId={1} topicName="Analisi" position={1} total={1} submitAnswer={vi.fn()}
          submitPhoto={vi.fn()} reveal={vi.fn()} onSaved={vi.fn()} onNext={vi.fn()} isLast />
      </MemoryRouter>,
    )
  }

  it.each(["incolla", "drop"])("apre e importa un PDF tramite %s con gli allegati chiusi", async (method) => {
    renderQuestion()
    expect(screen.getByRole("button", { name: "Foto o PDF del quaderno" }).getAttribute("aria-expanded")).toBe("false")
    if (method === "incolla") {
      fireEvent.paste(screen.getByRole("textbox", { name: "La tua risposta" }), { clipboardData: { files: [pdf()] } })
    } else {
      fireEvent.drop(screen.getByRole("article"), { dataTransfer: { files: [pdf()] } })
    }
    expect((await screen.findByAltText("Miniatura pagina 1")).getAttribute("src")).toBe(page1)
    expect(screen.getByRole("button", { name: /Foto o PDF del quaderno/ }).getAttribute("aria-expanded")).toBe("true")
    expect(api.renderPdfPages).toHaveBeenCalledOnce()
  })

  it("apre il QR dalla scorciatoia senza aprire prima gli allegati", async () => {
    renderQuestion()
    fireEvent.click(screen.getByRole("button", { name: "Scatta dal telefono" }))
    expect(await screen.findByAltText("QR Code per il telefono")).toBeDefined()
    expect(api.createPhoneBridgeSession).toHaveBeenCalledWith(4, "Foto o PDF dello svolgimento")
  })
})
