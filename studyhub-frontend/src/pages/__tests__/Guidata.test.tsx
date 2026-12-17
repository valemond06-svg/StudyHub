import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { api, type GuidedMoment } from "@/lib/api"
import { studyApi } from "@/lib/api-study"
import { PlanBlockRow } from "@/components/study/PlanBlockRow"
import { Guidata } from "../Guidata"

vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>()
  return { ...actual, api: { getGuidedLesson: vi.fn(), getLecture: vi.fn(), checkGuidedQuaderno: vi.fn(), renderPdfPages: vi.fn() } }
})

vi.mock("@/lib/api-study", () => ({
  workloadKey: ["workload"],
  studyApi: { createNote: vi.fn(), markDone: vi.fn(), undoDone: vi.fn() },
}))

const moment: GuidedMoment = {
  titolo: "Primo momento",
  inizio_s: 120,
  fine_s: 200,
  idea: "Una proprietà",
  semplice: "La proprietà spiegata",
  contesto: "",
  lavagna: [],
  verifica: [],
  quaderno: {
    consegna: "Calcola la derivata.",
    minuti: 2,
    suggerimento: "Usa la regola del prodotto.",
    passi: ["Deriva i due fattori."],
    risultato: "Risultato atteso",
  },
}
const image = "data:image/jpeg;base64,YQ=="
const noteLabel = "Appunti o risposta finale (facoltativo)"
const checkLabel = "Fai controllare all'AI"
const saveLabel = "Salva esercizio nel Quaderno"

beforeEach(() => {
  vi.resetAllMocks()
  window.scrollTo = vi.fn()
  vi.mocked(api.getLecture).mockResolvedValue({ id: 8, course_id: 7 })
  vi.mocked(api.getGuidedLesson).mockResolvedValue({
    status: "pronta",
    audio: {},
    lesson: {
      titolo: "Lezione sulle derivate", lecture_id: 8, perche_conta: "", prima_di_iniziare: [],
      porta_a_casa: [], segnali_esame: [], ascolto: "",
      momenti: [moment, { ...moment, titolo: "Secondo momento", inizio_s: 210, fine_s: 290 }],
    },
  })
  vi.mocked(api.renderPdfPages).mockResolvedValue({ pages: [image], total_pages: 1, truncated: false })
})

async function openNotebook() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/lezione/8/guidata"]}>
        <Routes>
          <Route path="/lezione/:lectureId/guidata" element={<Guidata />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  fireEvent.click(await screen.findByRole("button", { name: "Inizia" }))
  fireEvent.click(screen.getByRole("button", { name: "Quaderno" }))
  return client
}

describe("Copertura degli argomenti della guidata", () => {
  const key = ["study-topic-coverage", 7]

  it("invalida la copertura alla fine della lezione", async () => {
    const client = await openNotebook()
    client.setQueryData(key, [])
    fireEvent.click(screen.getByRole("button", { name: "Fine" }))
    fireEvent.click(screen.getByRole("button", { name: "Segna come fatta" }))
    await waitFor(() => expect(client.getQueryState(key)?.isInvalidated).toBe(true))
    expect(studyApi.markDone).toHaveBeenCalledOnce()
  })

  it.each([false, true])("invalida la copertura dal piano con done=%s", async (done) => {
    const client = new QueryClient()
    client.setQueryData(key, [])
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <PlanBlockRow block={{
            id: "8", item_id: "guidata:8", date: "2026-12-17", start: null, end: null,
            minutes: 20, course: "Analisi", course_id: 7, kind: "guidata", title: "Derivate",
            link: "/lezione/8/guidata", done,
          }} />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    fireEvent.click(screen.getByRole("button", { name: done ? "Annulla" : "Fatto" }))
    await waitFor(() => expect(client.getQueryState(key)?.isInvalidated).toBe(true))
    expect(done ? studyApi.undoDone : studyApi.markDone).toHaveBeenCalledOnce()
  })
})

describe("Quaderno della Lezione Guidata", () => {
  it("verifica foto e appunti e salva consegna, appunti e feedback nel Quaderno", async () => {
    vi.mocked(api.checkGuidedQuaderno).mockResolvedValue({
      esito: "parziale",
      feedback_md: "Hai trovato il **primo termine**.",
      errore_principale: "Manca un termine.",
      prossimo_passo: "Sviluppa il secondo fattore.",
      foto: { allegate: 1, lette: 0, avviso: "Una pagina era poco leggibile." },
    })
    vi.mocked(studyApi.createNote).mockImplementation(async (note) => ({
      ...note, id: 42, topic_id: null, created_at: "", updated_at: "",
    }))
    await openNotebook()
    const check = screen.getByRole("button", { name: checkLabel })
    expect(check).toHaveProperty("disabled", true)
    fireEvent.paste(window, { clipboardData: { files: [new File(["%PDF-1.7"], "appunti.pdf", { type: "application/pdf" })] } })
    expect(await screen.findByAltText("Miniatura pagina 1")).toBeDefined()
    fireEvent.change(screen.getByRole("textbox", { name: noteLabel }), { target: { value: "  Derivata di x²  " } })
    fireEvent.click(check)

    expect(await screen.findByText("Parziale")).toBeDefined()
    expect(screen.getByText("primo termine").tagName).toBe("STRONG")
    expect(screen.getByText("Manca un termine.")).toBeDefined()
    expect(screen.getByText("Sviluppa il secondo fattore.")).toBeDefined()
    expect(screen.getByText("Una pagina era poco leggibile.")).toBeDefined()
    expect(api.checkGuidedQuaderno).toHaveBeenCalledExactlyOnceWith(8, 0, { images: [image], text: "Derivata di x²" })

    fireEvent.click(screen.getByRole("button", { name: saveLabel }))
    const link = await screen.findByRole("link", { name: "Apri nel Quaderno" })
    expect(link.getAttribute("href")).toBe("/quaderno")
    expect(studyApi.createNote).toHaveBeenCalledExactlyOnceWith({
      course_id: 7, lecture_id: 8, timestamp_s: 120, tags: ["esercizio", "guidata"],
      body: expect.stringContaining("Calcola la derivata."),
    })
    const savedBody = vi.mocked(studyApi.createNote).mock.calls[0][0].body
    for (const text of ["Derivata di x²", "Parziale", "**primo termine**", "Manca un termine.", "Sviluppa il secondo fattore.", "Una pagina era poco leggibile."]) {
      expect(savedBody).toContain(text)
    }

    fireEvent.click(screen.getByTitle("Secondo momento"))
    fireEvent.click(screen.getByRole("button", { name: "Quaderno" }))
    expect(screen.getByRole("textbox", { name: noteLabel })).toHaveProperty("value", "")
    expect(screen.queryByAltText("Miniatura pagina 1")).toBeNull()
    expect(screen.queryByText("Parziale")).toBeNull()
    expect(screen.queryByRole("link", { name: "Apri nel Quaderno" })).toBeNull()
  })

  it("verifica il solo testo e permette di riprovare dopo un errore", async () => {
    vi.mocked(api.getLecture).mockResolvedValue({ id: 8 })
    vi.mocked(api.checkGuidedQuaderno)
      .mockRejectedValueOnce(new Error("Controllo temporaneamente indisponibile."))
      .mockResolvedValueOnce({ esito: "corretto", feedback_md: "Tutti i passaggi tornano.", errore_principale: "", prossimo_passo: "" })
    await openNotebook()
    expect(screen.queryByRole("button", { name: saveLabel })).toBeNull()
    fireEvent.change(screen.getByRole("textbox", { name: noteLabel }), { target: { value: "Risposta senza foto" } })
    fireEvent.click(screen.getByRole("button", { name: checkLabel }))
    expect((await screen.findByRole("alert")).textContent).toBe("Controllo temporaneamente indisponibile.")
    fireEvent.click(screen.getByRole("button", { name: checkLabel }))
    expect(await screen.findByText("Corretto")).toBeDefined()
    expect(api.checkGuidedQuaderno).toHaveBeenLastCalledWith(8, 0, { images: [], text: "Risposta senza foto" })
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("disabilita il controllo AI mentre un allegato e in caricamento", async () => {
    let finishPdf!: (value: { pages: string[]; total_pages: number; truncated: boolean }) => void
    vi.mocked(api.renderPdfPages).mockImplementation(() => new Promise((resolve) => { finishPdf = resolve }))
    await openNotebook()
    fireEvent.change(screen.getByRole("textbox", { name: noteLabel }), { target: { value: "Bozza" } })
    const check = screen.getByRole("button", { name: checkLabel })
    expect(check).toHaveProperty("disabled", false)
    fireEvent.paste(window, { clipboardData: { files: [new File(["%PDF-1.7"], "appunti.pdf", { type: "application/pdf" })] } })
    expect(check).toHaveProperty("disabled", true)
    await waitFor(() => expect(api.renderPdfPages).toHaveBeenCalledOnce())
    finishPdf({ pages: [image], total_pages: 1, truncated: false })
    expect(await screen.findByAltText("Miniatura pagina 1")).toBeDefined()
    expect(check).toHaveProperty("disabled", false)
  })
})
