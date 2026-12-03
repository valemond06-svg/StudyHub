import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { CommandPalette } from "@/components/command-palette"
import { MainLayout } from "@/components/layout/MainLayout"
import { useUIStore } from "@/store/ui"
import { api } from "@/lib/api"
import { toSearchResponse, type SearchResponse } from "@/lib/search"
import QRCode from "qrcode"

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api")
  return {
    ...actual,
    api: { search: vi.fn(), searchSemantic: vi.fn(), getCourses: vi.fn(), getLecture: vi.fn(), getNotifications: vi.fn(), markNotificationsRead: vi.fn(), createPhoneLoginCode: vi.fn() },
  }
})

vi.mock("qrcode", () => ({ default: { toDataURL: vi.fn() } }))

function Where() {
  const loc = useLocation()
  return <div data-testid="where">{loc.pathname}{loc.search}</div>
}

function renderApp(path = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route element={<MainLayout />}>
            <Route path="*" element={<Where />} />
          </Route>
        </Routes>
        <CommandPalette />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  useUIStore.setState({ theme: "system", sidebarOpen: false, sidebarCollapsed: false, commandPaletteOpen: false })
  vi.mocked(api.getNotifications).mockResolvedValue([])
  vi.mocked(api.getCourses).mockResolvedValue([])
  vi.mocked(api.searchSemantic).mockResolvedValue({ results: [], semantic: false })
  Element.prototype.scrollIntoView = vi.fn()
})

describe("Ricerca globale", () => {
  it("Ctrl+K apre la palette da qualsiasi punto e la richiude", async () => {
    renderApp()
    expect(screen.queryByRole("dialog")).toBeNull()
    fireEvent.keyDown(window, { key: "k", ctrlKey: true })
    expect(await screen.findByRole("dialog")).toBeDefined()
    fireEvent.keyDown(window, { key: "k", metaKey: true })
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  })

  it("mostra i risultati reali raggruppati e apre la lezione al minuto giusto", async () => {
    vi.mocked(api.search).mockResolvedValue({
      semantic: true,
      results: [
        { id: 11, kind: "transcript", group: "lezioni", title: "Lezione 12", snippet: "la [[trasformata]] di Laplace", course: "Analisi", courseId: 25782, docId: 5, noteId: null, lectureId: 190, page: null, tStart: 754.2, heading: null, score: 1 },
        { id: 12, kind: "pdf", group: "documenti", title: "dispense.pdf", snippet: "", course: "Analisi", courseId: 25782, docId: 8, noteId: null, lectureId: null, page: 7, tStart: null, heading: null, score: 0.5 },
      ],
    })
    renderApp()
    act(() => useUIStore.getState().setCommandPaletteOpen(true))
    fireEvent.change(await screen.findByRole("textbox", { name: "Cerca nel materiale" }), { target: { value: "laplace" } })
    expect(await screen.findByTestId("gruppo-lezioni")).toBeDefined()
    expect(screen.getByTestId("gruppo-documenti")).toBeDefined()
    expect(screen.getByText("trasformata").tagName).toBe("MARK")
    expect(api.search).toHaveBeenCalledWith("laplace", { limit: 20, signal: expect.any(AbortSignal) })
    fireEvent.click(screen.getByText("Lezione 12"))
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/corsi/25782?lezione=190&t=754"))
  })

  it("apre il PDF alla pagina del risultato nel visore dell'app", async () => {
    vi.mocked(api.search).mockResolvedValue({
      semantic: false,
      results: [{ id: 12, kind: "pdf", group: "documenti", title: "dispense.pdf", snippet: "", course: null, courseId: null, docId: 8, noteId: null, lectureId: null, page: 7, tStart: null, heading: null, score: 1 }],
    })
    renderApp()
    act(() => useUIStore.getState().setCommandPaletteOpen(true))
    fireEvent.change(await screen.findByRole("textbox", { name: "Cerca nel materiale" }), { target: { value: "teorema" } })
    const hit = await screen.findByText("dispense.pdf")
    expect(screen.getByText("Risultati della ricerca per parole.")).toBeDefined()
    fireEvent.click(hit)
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/documento/8?pagina=7"))
  })

  it("mostra il GET mentre il POST attende e aggiunge i risultati semantici senza duplicati", async () => {
    const lexical = { id: 1, doc_id: 1, kind: "pdf", title: "Dispensa lessicale" }
    const semantic = { id: 2, doc_id: 2, kind: "pdf", title: "Dispensa semantica" }
    vi.mocked(api.search).mockResolvedValue(toSearchResponse({ results: [lexical] }))
    let finishSemantic!: (response: SearchResponse) => void
    vi.mocked(api.searchSemantic).mockImplementation(() => new Promise((resolve) => { finishSemantic = resolve }))
    renderApp()
    act(() => useUIStore.getState().setCommandPaletteOpen(true))
    fireEvent.change(await screen.findByRole("textbox", { name: "Cerca nel materiale" }), { target: { value: "matrice" } })
    expect(await screen.findByText(lexical.title)).toBeDefined()
    expect(api.searchSemantic).toHaveBeenCalledOnce()
    expect(screen.queryByText("Ricerca in corso…")).toBeNull()
    expect(screen.queryByText(semantic.title)).toBeNull()
    await act(async () => finishSemantic(toSearchResponse({ semantic: true, results: [semantic, lexical] })))
    expect(await screen.findByText(semantic.title)).toBeDefined()
    expect(screen.getAllByText(lexical.title)).toHaveLength(1)
  })

  it("ignora il completamento semantico della query precedente", async () => {
    const old = { id: 3, doc_id: 3, kind: "pdf", title: "Risultato superato" }
    const current = { id: 4, doc_id: 4, kind: "pdf", title: "Risultato attuale" }
    let finishOld!: (response: SearchResponse) => void
    vi.mocked(api.search).mockResolvedValueOnce(toSearchResponse({ results: [] }))
      .mockResolvedValueOnce(toSearchResponse({ results: [current] }))
    vi.mocked(api.searchSemantic).mockImplementationOnce(() => new Promise((resolve) => { finishOld = resolve }))
    renderApp()
    act(() => useUIStore.getState().setCommandPaletteOpen(true))
    const input = await screen.findByRole("textbox", { name: "Cerca nel materiale" })
    fireEvent.change(input, { target: { value: "prima" } })
    expect(await screen.findByText("Ricerca per significato in corso…")).toBeDefined()
    const signal = vi.mocked(api.searchSemantic).mock.calls[0][1]?.signal
    fireEvent.change(input, { target: { value: "seconda" } })
    expect(await screen.findByText(current.title)).toBeDefined()
    await act(async () => finishOld(toSearchResponse({ semantic: true, results: [old] })))
    expect(signal?.aborted).toBe(true)
    expect(screen.queryByText(old.title)).toBeNull()
  })

  it("apre una nota priva di documento nel Quaderno anche quando è collegata a una lezione", async () => {
    vi.mocked(api.search).mockResolvedValue(toSearchResponse({
      results: [{ id: 12, kind: "note", title: "Mia nota", note_id: 12, doc_id: null, lecture_id: 4, t_start: 22 }],
    }))
    renderApp()
    act(() => useUIStore.getState().setCommandPaletteOpen(true))
    fireEvent.change(await screen.findByRole("textbox", { name: "Cerca nel materiale" }), { target: { value: "teorema" } })
    fireEvent.click(await screen.findByText("Mia nota"))
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/quaderno?nota=12"))
  })

  it("mostra in italiano il detail di errore del backend", async () => {
    const { ApiError } = await vi.importActual<typeof import("@/lib/api")>("@/lib/api")
    vi.mocked(api.search).mockRejectedValue(new ApiError(500, "Indice di ricerca non disponibile"))
    renderApp()
    act(() => useUIStore.getState().setCommandPaletteOpen(true))
    fireEvent.change(await screen.findByRole("textbox", { name: "Cerca nel materiale" }), { target: { value: "xx" } })
    expect((await screen.findByRole("alert")).textContent).toContain("Indice di ricerca non disponibile")
  })
})

describe("Layout", () => {
  it("collega il telefono alla pagina corrente e mostra solo i link Tailscale", async () => {
    const tailscale = "http://studyhub.example.test:8765/collega/primo"
    const lan = "http://192.168.1.2:8765/collega/primo"
    const second = "http://studyhub.example.test:8765/collega/secondo"
    const clipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard")
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } })
    vi.mocked(QRCode.toDataURL).mockResolvedValue("data:image/png;base64,YQ==" as never)
    vi.mocked(api.createPhoneLoginCode)
      .mockResolvedValueOnce({ expires_in: 300, urls: [{ kind: "tailscale", label: "Tailscale", url: tailscale }, { kind: "lan", label: "Wi-Fi locale", url: lan }] })
      .mockResolvedValueOnce({ expires_in: 300, urls: [{ kind: "tailscale", label: "Tailscale", url: second }] })
      .mockResolvedValueOnce({ expires_in: 300, urls: [{ kind: "lan", label: "Wi-Fi locale", url: lan }] })

    try {
      renderApp("/corsi/7?tab=lezioni")
      expect(api.createPhoneLoginCode).not.toHaveBeenCalled()
      fireEvent.click(screen.getByRole("button", { name: "Collega telefono" }))
      const dialog = within(screen.getByRole("dialog", { name: "Collega telefono" }))
      expect(await dialog.findByAltText("QR Code per il telefono")).toBeDefined()
      expect(dialog.getByText(/monouso e vale 5 minuti/)).toBeDefined()
      expect(api.createPhoneLoginCode).toHaveBeenCalledExactlyOnceWith("/corsi/7?tab=lezioni")
      expect(QRCode.toDataURL).toHaveBeenLastCalledWith(tailscale, { width: 240, margin: 1 })

      expect(dialog.queryByText("Wi-Fi locale")).toBeNull()
      expect(dialog.queryByRole("combobox", { name: "Connessione" })).toBeNull()
      fireEvent.click(dialog.getByRole("button", { name: "Copia link" }))
      expect(await dialog.findByRole("button", { name: "Copiato ✓" })).toBeDefined()
      expect(writeText).toHaveBeenCalledWith(tailscale)

      fireEvent.click(dialog.getByRole("button", { name: "Genera nuovo QR" }))
      expect(await dialog.findByDisplayValue(second)).toBeDefined()
      expect(api.createPhoneLoginCode).toHaveBeenCalledTimes(2)
      fireEvent.click(dialog.getByRole("button", { name: "Genera nuovo QR" }))
      expect((await dialog.findByRole("alert")).textContent).toBe("Attiva Tailscale su PC e telefono")
      expect(dialog.queryByAltText("QR Code per il telefono")).toBeNull()
      expect(QRCode.toDataURL).toHaveBeenLastCalledWith(second, { width: 240, margin: 1 })
      fireEvent.click(dialog.getByRole("button", { name: "Chiudi" }))
      expect(screen.queryByRole("dialog", { name: "Collega telefono" })).toBeNull()
    } finally {
      if (clipboard) Object.defineProperty(navigator, "clipboard", clipboard)
      else Reflect.deleteProperty(navigator, "clipboard")
    }
  })

  it("il menu mobile parte chiuso, si apre dal pulsante e si chiude con Esc o cambiando pagina", async () => {
    renderApp()
    const sidebar = document.getElementById("app-sidebar")!
    expect(sidebar.getAttribute("data-open")).toBe("false")
    expect(screen.queryByTestId("sidebar-backdrop")).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "Apri menu" }))
    expect(sidebar.getAttribute("data-open")).toBe("true")
    fireEvent.keyDown(window, { key: "Escape" })
    expect(sidebar.getAttribute("data-open")).toBe("false")
    fireEvent.click(screen.getByRole("button", { name: "Apri menu" }))
    fireEvent.click(screen.getByRole("link", { name: "Corsi" }))
    await waitFor(() => expect(sidebar.getAttribute("data-open")).toBe("false"))
    expect(screen.getByTestId("where").textContent).toBe("/corsi")
  })

  it("il campanello mostra le notifiche non lette senza duplicati", async () => {
    vi.mocked(api.getNotifications).mockResolvedValue([
      { id: 1, kind: "errore", course_id: null, title: "Panopto: login necessario", body: "", ref: null, read: 0, course: null, created_at: "2026-11-24" },
      { id: 2, kind: "errore", course_id: null, title: "Panopto: login necessario", body: "", ref: null, read: 0, course: null, created_at: "2026-11-23" },
      { id: 3, kind: "file", course_id: 7, title: "Nuovo file", body: "", ref: null, read: 1, course: "Analisi", created_at: "2026-11-22" },
    ])
    renderApp()
    expect(await screen.findByRole("button", { name: "Notifiche: 1 non lette" })).toBeDefined()
  })
})
