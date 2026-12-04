import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import type { ReactNode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { setCsrfToken } from "@/lib/api"
import { workloadKey, type CourseWorkload, type FocusSession } from "@/lib/api-study"
import { useFocusDraft, useStudyPlan } from "@/lib/study-navigation"
import { OggiStudy } from "@/components/home/OggiStudy"
import { FocusWidget } from "@/components/study/FocusWidget"
import { SystemStatusPanel } from "@/components/study/SystemStatusPanel"
import { LecturePanel } from "@/components/study/LecturePanel"
import { FlashcardPage } from "@/pages/Flashcard"
import { Diagnostico } from "@/pages/Diagnostico"
import { Impara } from "@/pages/Impara"
import { Piano } from "@/pages/Piano"
import { Quaderno } from "@/pages/Quaderno"
import * as f from "@/lib/__fixtures__/study-api"

type Handler = (route: string, body: unknown) => Response | undefined
const calls: { route: string; body: unknown }[] = []
const algebraWorkload: CourseWorkload = {
  course_id: 7, nome: "Algebra", esame: "2027-01-18", cfu: 6, cfu_confermati: false,
  prep: 35, prep_dichiarata: false, budget_h: 114, crediti_h: 0, restante_h: 74.1,
  ripartizione: { guidate: 20, teoria: 8.44, esercizi: 42.66, simulazioni: 3 },
  appunti: { documenti: 0, pagine: 0, argomenti_coperti: 0, crediti_h: 0 },
}
const workloadPut = "PUT /api/courses/7/workload"
const defaults: Record<string, unknown> = {
  "GET /api/courses": [f.course],
  "GET /api/courses/7/lectures": [f.lecture],
  "GET /api/plan/scheduled": f.scheduled,
  "GET /api/plan/workload": { courses: [], total_h: 0 },
  "GET /api/settings/availability": f.availability,
}

function backend(handler: Handler) {
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const route = `${init?.method ?? "GET"} ${input}`
    const body: unknown = init?.body ? JSON.parse(String(init.body)) : undefined
    calls.push({ route, body })
    return handler(route, body) ?? (route in defaults ? Response.json(defaults[route]) : Response.json({ detail: `Fixture mancante per ${route}` }, { status: 500 }))
  }))
}

function mount(children: ReactNode, url = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 0, gcTime: 0 } } })
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[url]}>{children}</MemoryRouter></QueryClientProvider>)
}

beforeEach(() => {
  calls.length = 0
  setCsrfToken("test-csrf")
  useStudyPlan.setState({ missedDay: undefined })
  useFocusDraft.setState({ draft: null })
  vi.spyOn(window, "scrollTo").mockImplementation(() => {})
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  setCsrfToken(null)
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe("Oggi e piano", () => {
  it("mostra sotto il corso il riepilogo degli appunti personali", async () => {
    const course = { ...algebraWorkload, appunti: { documenti: 2, pagine: 5, argomenti_coperti: 3, crediti_h: 1.67 } }
    const other = { ...algebraWorkload, course_id: 8, nome: "Fisica" }
    backend((route) => route === "GET /api/plan/workload"
      ? Response.json({ courses: [course, other], total_h: 148.2 })
      : undefined)
    mount(<Piano />, "/piano")
    const notes = await screen.findByText("Dai tuoi appunti: 3 argomenti, 5 pagine")
    expect(notes.closest("li")).toBe(screen.getByText("Algebra").closest("li"))
    expect(screen.getAllByRole("link", { name: "Test di livello" }).map((link) => link.getAttribute("href")))
      .toEqual(["/test-di-livello/7", "/test-di-livello/8"])
    expect(screen.queryAllByText(/Dai tuoi appunti/)).toHaveLength(1)
  })

  it("segna e toglie un argomento già studiato dal carico per esame", async () => {
    let manual = false
    backend((route) => {
      if (route === "GET /api/plan/workload") {
        return Response.json({ courses: [algebraWorkload], total_h: algebraWorkload.restante_h })
      }
      if (route === "GET /api/courses/7/topics/coverage") {
        return Response.json([
          { id: 1, name: "Spazi vettoriali", auto: true, manual: false },
          { id: 2, name: "Matrici", auto: false, manual },
        ])
      }
      if (route === "PUT /api/topics/2/coverage" || route === "DELETE /api/topics/2/coverage") {
        manual = route.startsWith("PUT")
        return new Response(null, { status: 204 })
      }
    })
    mount(<Piano />, "/piano")
    fireEvent.click(await screen.findByText("Argomenti già studiati"))

    const auto = await screen.findByRole<HTMLInputElement>("checkbox", { name: /Spazi vettoriali.*dai tuoi appunti/ })
    expect(auto.checked).toBe(true)
    expect(auto.disabled).toBe(true)
    const manualTopic = screen.getByRole<HTMLInputElement>("checkbox", { name: "Matrici" })
    expect(manualTopic.checked).toBe(false)

    fireEvent.click(manualTopic)
    await waitFor(() => {
      expect(manualTopic.checked).toBe(true)
      expect(manualTopic.disabled).toBe(false)
    })

    fireEvent.click(manualTopic)
    await waitFor(() => {
      expect(manualTopic.checked).toBe(false)
      expect(manualTopic.disabled).toBe(false)
    })
    expect(calls.filter(({ route }) => route.includes("/api/topics/2/coverage")).map(({ route }) => route)).toEqual([
      "PUT /api/topics/2/coverage", "DELETE /api/topics/2/coverage",
    ])
    expect(calls.filter(({ route }) => route === "GET /api/plan/workload")).toHaveLength(3)
  })

  it("mostra il carico per esame e salva CFU e preparazione al rilascio del cursore", async () => {
    let course = algebraWorkload
    const url = workloadPut
    backend((route, body) => {
      if (route === "GET /api/plan/workload") return Response.json({ courses: [course], total_h: course.restante_h })
      if (route === url) {
        const values = body as { cfu?: number; prep_percent?: number }
        if (values.cfu !== undefined) course = { ...course, cfu: values.cfu, cfu_confermati: true, restante_h: 98.8 }
        if (values.prep_percent !== undefined) course = { ...course, prep: values.prep_percent, prep_dichiarata: true, restante_h: 76 }
        return new Response(null, { status: 204 })
      }
    })
    mount(<Piano />, "/piano")
    const slider = await screen.findByRole("slider", { name: "Già preparato · Algebra" })
    expect(screen.getByText("Carico per esame")).toBeDefined()
    expect(screen.getByText("CFU stimati")).toBeDefined()
    expect(screen.getByText("74,1 h restanti in totale")).toBeDefined()
    expect(await screen.findByText(/h disponibili nel piano/)).toBeDefined()
    expect(slider.getAttribute("step")).toBe("5")

    const cfu = screen.getByRole("spinbutton", { name: "CFU di Algebra" })
    fireEvent.change(cfu, { target: { value: "8" } })
    fireEvent.blur(cfu)
    expect(await screen.findByText("98,8 h restanti in totale")).toBeDefined()
    expect(screen.queryByText("CFU stimati")).toBeNull()
    fireEvent.pointerDown(slider)
    fireEvent.change(slider, { target: { value: "45" } })
    fireEvent.change(slider, { target: { value: "50" } })
    expect(calls.filter(({ route }) => route === url)).toEqual([{ route: url, body: { cfu: 8 } }])
    fireEvent.pointerUp(document.body)
    expect(await screen.findByText("76 h restanti in totale")).toBeDefined()
    expect(calls.filter(({ route }) => route === url)).toEqual([
      { route: url, body: { cfu: 8 } }, { route: url, body: { prep_percent: 50 } },
    ])
  })

  it("salva un solo valore dopo le frecce e mantiene il focus durante la richiesta", async () => {
    let course = algebraWorkload
    backend((route) => {
      if (route === "GET /api/plan/workload") return Response.json({ courses: [course], total_h: course.restante_h })
      if (route === workloadPut) {
        course = { ...course, prep: 45, prep_dichiarata: true }
        return new Response(null, { status: 204 })
      }
    })
    mount(<Piano />, "/piano")
    const slider = await screen.findByRole<HTMLInputElement>("slider")
    slider.focus()
    vi.useFakeTimers()
    for (const value of ["40", "45"]) {
      fireEvent.keyDown(slider, { key: "ArrowRight" })
      fireEvent.change(slider, { target: { value } })
      fireEvent.keyUp(slider, { key: "ArrowRight" })
      await act(() => vi.advanceTimersByTimeAsync(150))
      expect(calls.filter(({ route }) => route === workloadPut)).toEqual([])
    }
    await act(() => vi.advanceTimersByTimeAsync(150))
    expect(calls.filter(({ route }) => route === workloadPut)).toEqual([{ route: workloadPut, body: { prep_percent: 45 } }])
    expect(document.activeElement).toBe(slider)
    expect(slider.disabled).toBe(false)
  })

  it("ripristina il valore salvato quando la modifica del cursore fallisce", async () => {
    backend((route) => {
      if (route === "GET /api/plan/workload") return Response.json({ courses: [algebraWorkload], total_h: 74.1 })
      if (route === workloadPut) return Response.json({ detail: "Salvataggio fallito" }, { status: 500 })
    })
    mount(<Piano />, "/piano")
    const slider = await screen.findByRole<HTMLInputElement>("slider")
    fireEvent.pointerDown(slider)
    fireEvent.change(slider, { target: { value: "50" } })
    fireEvent.pointerUp(document.body)
    expect(await screen.findByText(/Salvataggio fallito/)).toBeDefined()
    expect(slider.value).toBe("35")
    fireEvent.blur(slider)
    expect(calls.filter(({ route }) => route === workloadPut)).toEqual([{ route: workloadPut, body: { prep_percent: 50 } }])
  })

  it("mostra minuti, arretrato, conto alla rovescia e collegamenti ai blocchi", async () => {
    backend((route) => {
      if (route === "GET /api/review/today?limit=1") return Response.json(f.review)
      if (route === "GET /api/plan/scheduled") return Response.json({
        ...f.scheduled,
        blocks: [
          f.scheduledBlock,
          { ...f.scheduledBlock, id: "guidata:9@oggi", item_id: "guidata:9", title: "Lezione guidata",
            kind: "guidata", link: "/guidata/9", start: "10:00", end: "10:25" },
          { ...f.scheduledBlock, id: "guidata:42@domani", date: "2026-11-26", title: "Lezione di domani" },
        ],
      })
    })
    mount(<OggiStudy />)
    expect((await screen.findByRole("link", { name: /Esercizi · Cambio di base/ })).getAttribute("href")).toBe("/studio/7?duration=25&topic=17&block_id=esercizi%3A7%3A17")
    expect(screen.getAllByRole("link", { name: /^Inizia / }).map((link) => link.getAttribute("aria-label")))
      .toEqual(["Inizia Lezione guidata", "Inizia Esercizi · Cambio di base"])
    expect(screen.getByText(/15:40–16:05/)).toBeDefined()
    expect(await screen.findByText("3 min")).toBeDefined()
    expect(screen.getByText("7 carte dovute · 4 in arretrato")).toBeDefined()
    expect(screen.getByText(/Tra 6 giorni/)).toBeDefined()
    expect(screen.getByRole("link", { name: "Ripassa le flashcard" }).getAttribute("href")).toBe("/flashcard?ripasso=1")
    fireEvent.click(screen.getByRole("button", { name: "Avvia focus per Esercizi · Cambio di base" }))
    expect(useFocusDraft.getState().draft).toEqual({
      courseId: 7, task: "Esercizi · Cambio di base", minutes: 25, blockId: "esercizi:7:17",
    })
  })

  it("salva ore e giorni liberi e presenta i blocchi ricalcolati", async () => {
    backend((route, body) => {
      if (route === "PUT /api/settings/availability") return Response.json(body)
      if (route === "POST /api/plan/skip") return new Response(null, { status: 204 })
      if (route === `GET /api/plan/scheduled?missed_day=${f.day}`) return Response.json({
        ...f.scheduled, stale: true, blocks: [{ ...f.scheduledBlock, date: "2026-11-26", start: null, end: null }],
        changes: [{ ...f.recomputed.changes[0], title: f.scheduledBlock.title, course: f.scheduledBlock.course }],
      })
    })
    mount(<Piano />, "/piano")
    fireEvent.change(await screen.findByLabelText("Lunedì"), { target: { value: "1.5" } })
    fireEvent.change(screen.getByLabelText("Giorno libero"), { target: { value: "2026-11-30" } })
    fireEvent.click(screen.getByRole("button", { name: "Aggiungi giorno libero" }))
    fireEvent.click(screen.getByRole("button", { name: "Salva disponibilità" }))
    expect(await screen.findByText("Disponibilità salvata.")).toBeDefined()
    expect(calls).toContainEqual({ route: "PUT /api/settings/availability", body: { hours_by_weekday: [1.5, 2, 2, 2, 2, 1, 0], days_off: ["2026-11-29", "2026-11-30"] } })
    fireEvent.click(await screen.findByRole("button", { name: "Ho saltato oggi" }))
    expect(await screen.findByText(/Esercizi · Cambio di base.+Nuova data/)).toBeDefined()
    expect(await screen.findByText("Piano del Brain non aggiornato.")).toBeDefined()
    expect(calls).toContainEqual({ route: "POST /api/plan/skip", body: { date: f.day } })
    expect(useStudyPlan.getState().missedDay).toBe(f.day)
  })

  it("mostra il motivo dei blocchi senza spazio, gli obiettivi e consente fatto e annulla", async () => {
    let done = false
    backend((route) => {
      if (route === "POST /api/plan/done") { done = true; return new Response(null, { status: 204 }) }
      if (route === "DELETE /api/plan/done/esercizi%3A7%3A17") { done = false; return new Response(null, { status: 204 }) }
      if (route === "GET /api/plan/scheduled") return Response.json({
        ...f.scheduled, blocks: [{ ...f.scheduledBlock, done }],
        unscheduled: [{ item_id: "teoria:7:18", course: "Algebra", minutes: 40, due: f.day, reason: "Capienza esaurita" }],
        exams: [...f.scheduled.exams, { course_id: 8, course: "Analisi 2", date: "2027-02-08", kind: "obiettivo" }],
      })
    })
    mount(<Piano />, "/piano")
    fireEvent.click(await screen.findByText("Non ci sta (1)"))
    expect(screen.getByText(/Capienza esaurita/)).toBeDefined()
    expect(screen.getByText(/Provvisorio/)).toBeDefined()
    expect(screen.getByText(/Appello ufficiale/)).toBeDefined()
    fireEvent.click(screen.getByRole("button", { name: "Fatto" }))
    fireEvent.click(await screen.findByRole("button", { name: "Annulla" }))
    expect(await screen.findByRole("button", { name: "Fatto" })).toBeDefined()
    expect(calls).toContainEqual({ route: "POST /api/plan/done", body: { id: "esercizi:7:17", minutes: 25 } })
  })

  it("modifica con un solo PUT e ripete la stessa operazione in caso di errore", async () => {
    let failures = 1
    backend((route) => {
      if (route === "PUT /api/exams/3") return failures-- > 0
        ? Response.json({ detail: "Errore temporaneo" }, { status: 500 }) : Response.json({ id: 3 })
    })
    mount(<Piano />, "/piano")
    fireEvent.click(await screen.findByRole("button", { name: "Modifica" }))
    fireEvent.change(screen.getByLabelText("Data dell’appello"), { target: { value: "2026-12-02" } })
    fireEvent.click(screen.getByRole("button", { name: "Salva appello" }))
    expect(await screen.findByText("Errore temporaneo")).toBeDefined()
    fireEvent.click(screen.getByRole("button", { name: "Salva appello" }))
    await waitFor(() => expect(screen.queryByText("Modifica appello")).toBeNull())
    const edit = { route: "PUT /api/exams/3", body: { course_id: 7, date: "2026-12-02", kind: "orale", note: null } }
    expect(calls.filter(({ route }) => route.includes("/api/exams"))).toEqual([edit, edit])
  })
})

it("riprende il test, registra un non lo so e applica la preparazione solo su conferma", async () => {
  const first = {
    id: 33, course_id: 7, course_name: "Algebra", position: 0, closed_answered: 0, max_questions: 30,
    question: { id: 15, kind: "vero_falso", prompt_md: "È una matrice quadrata?", options: ["Falso", "Vero"] },
    can_finish: false, result: null, preparation_applied: false,
  }
  const answered = { ...first, position: 1, closed_answered: 1, question: null, can_finish: true }
  const finished = { ...answered, can_finish: false, result: {
    percent: 45, low: 25, high: 65, measured: 1, total: 1, exercises: [],
    chapters: [{ name: "Matrici", percent: 45, low: 25, high: 65,
      topics: [{ id: 16, name: "Matrice identità", status: "studiare", percent: 45 }] }],
  } }
  let state: unknown = first
  backend((route, body) => {
    if (route === "GET /api/diagnostic/33/next") return Response.json(state)
    if (route === "POST /api/diagnostic/33/answer") {
      state = answered
      return Response.json({ score: 0, feedback_md: null })
    }
    if (route === "POST /api/diagnostic/33/finish") {
      state = { ...finished, preparation_applied: (body as { apply_preparation: boolean }).apply_preparation }
      return Response.json(state)
    }
  })
  mount(<Routes><Route path="/test-di-livello/:courseId" element={<Diagnostico />} /></Routes>, "/test-di-livello/7?run=33")
  fireEvent.click(await screen.findByRole("button", { name: "Non lo so" }))
  fireEvent.click(await screen.findByRole("button", { name: "Vedi il risultato" }))
  expect(calls.find((call) => call.route.endsWith("/answer"))?.body).toEqual({ item_id: 15, position: 0, unknown: true })
  expect(await screen.findByText("Da studiare · 45%")).toBeTruthy()
  expect(screen.getByRole("link", { name: "Impara" }).getAttribute("href")).toBe("/impara/16")
  expect(screen.getByRole("link", { name: "Studio" }).getAttribute("href")).toBe("/studio/7?topic=16")
  expect(calls.filter((call) => call.route.endsWith("/finish")).map((call) => call.body))
    .toEqual([{ apply_preparation: false }])
  fireEvent.click(screen.getByRole("button", { name: "Imposta «Già preparato» al 45%" }))
  expect(await screen.findByText("Preparazione aggiornata nel Piano.")).toBeTruthy()
})

describe("Quaderno e flashcard", () => {
  it("apre direttamente la nota cercata anche se non è nella prima pagina", async () => {
    backend((route) => {
      if (route === "GET /api/notes/4") return Response.json(f.note)
      if (route.startsWith("GET /api/notes?")) return Response.json({ notes: [] })
    })
    mount(<Quaderno />, "/quaderno?nota=4")
    expect(await screen.findByText(/La matrice è invertibile/)).toBeDefined()
    expect(calls.filter(({ route }) => route.includes("/api/notes"))).toEqual([{ route: "GET /api/notes/4", body: undefined }])
    fireEvent.click(screen.getByRole("button", { name: "Tutte le note" }))
    expect(await screen.findByText("Nessuna nota corrisponde ai filtri.")).toBeDefined()
  })
  it("annulla la conferma pendente quando si torna dal dettaglio alla lista", async () => {
    backend((route) => {
      if (route === "GET /api/notes/4") return Response.json(f.note)
      if (route.startsWith("GET /api/notes?")) return Response.json({ notes: [{ ...f.note, id: 8, body: "Altra nota" }] })
    })
    mount(<Quaderno />, "/quaderno?nota=4")
    fireEvent.click(await screen.findByRole("button", { name: "Elimina" }))
    expect(screen.getByRole("button", { name: "Conferma eliminazione" })).toBeDefined()
    fireEvent.click(screen.getByRole("button", { name: "Tutte le note" }))
    expect(await screen.findByText("Altra nota")).toBeDefined()
    expect(screen.queryByRole("button", { name: "Conferma eliminazione" })).toBeNull()
    expect((screen.getByRole("button", { name: "Elimina" }) as HTMLButtonElement).disabled).toBe(false)
    expect((screen.getByRole("button", { name: "Modifica" }) as HTMLButtonElement).disabled).toBe(false)
    expect(calls.every(({ route }) => !route.startsWith("DELETE"))).toBe(true)
  })
  it("apre la lista filtrata quando si sceglie un tag nel dettaglio", async () => {
    const [tag] = f.note.tags
    backend((route) => {
      if (route === "GET /api/notes/4") return Response.json(f.note)
      if (route.startsWith("GET /api/notes?") && route.includes(`tag=${tag}`)) {
        return Response.json({ notes: [{ ...f.note, id: 8, body: "Nota con lo stesso tag" }] })
      }
    })
    mount(<Quaderno />, "/quaderno?nota=4")
    fireEvent.click(await screen.findByRole("button", { name: tag }))
    expect(await screen.findByText("Nota con lo stesso tag")).toBeDefined()
    expect((screen.getByPlaceholderText("Tutti i tag") as HTMLInputElement).value).toBe(tag)
    expect(screen.queryByRole("button", { name: "Tutte le note" })).toBeNull()
  })
  it("precompila la fonte dal player, mostra LaTeX e salva la nota", async () => {
    backend((route) => {
      if (route.startsWith("GET /api/notes?")) return Response.json({ notes: [f.note] })
      if (route === "POST /api/notes") return Response.json(f.note, { status: 201 })
    })
    mount(<Quaderno />, "/quaderno?nuova=1&corso=7&lezione=9&t=92.5")
    expect((await screen.findByLabelText("Secondi nel video") as HTMLInputElement).value).toBe("92.5")
    expect((await screen.findByLabelText("Lezione collegata") as HTMLSelectElement).value).toBe("9")
    expect((await screen.findByRole("link", { name: "Lezione a 1:32" })).getAttribute("href")).toBe("/corsi/7?lezione=9&t=92.5")
    fireEvent.change(screen.getByLabelText("Testo della nota"), { target: { value: f.note.body } })
    fireEvent.change(screen.getByLabelText(/Tag della nota/), { target: { value: "esame, matrice" } })
    fireEvent.click(screen.getByRole("button", { name: "Anteprima" }))
    expect(document.querySelectorAll(".katex").length).toBe(2)
    fireEvent.click(screen.getByRole("button", { name: "Salva nota" }))
    await waitFor(() => expect(screen.queryByLabelText("Testo della nota")).toBeNull())
    expect(calls).toContainEqual({ route: "POST /api/notes", body: { body: f.note.body, tags: ["esame", "matrice"], course_id: 7, lecture_id: 9, timestamp_s: 92.5, doc_id: null, page: null } })
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "matrice" } })
    fireEvent.click(screen.getByRole("button", { name: "Cerca" }))
    await waitFor(() => expect(calls.some(({ route }) => route.includes("q=matrice"))).toBe(true))
  })

  it("mostra la pagina del PDF e sospende una flashcard per il corso", async () => {
    let suspended = false
    backend((route) => {
      if (route.startsWith("GET /api/flashcards?")) return Response.json({ cards: [{ ...f.card, suspended }] })
      if (route.startsWith("GET /api/review/today?")) return Response.json(f.review)
      if (route === "PATCH /api/flashcards/10") {
        suspended = true
        return Response.json({ ...f.card, suspended })
      }
    })
    mount(<FlashcardPage />, "/flashcard?corso=7")
    expect((await screen.findByRole("link", { name: "Documento a pagina 12" })).getAttribute("href")).toBe("/documento/40?pagina=12")
    fireEvent.click(screen.getByRole("button", { name: "Sospendi" }))
    expect(await screen.findByText("Sospesa")).toBeDefined()
    expect(calls).toContainEqual({ route: "PATCH /api/flashcards/10", body: { suspended: true } })
  })

  it("apre la coda del ripasso usando le carte restituite da review/today", async () => {
    backend((route) => {
      if (route.startsWith("GET /api/flashcards?")) return Response.json({ cards: [f.card] })
      if (route.startsWith("GET /api/review/today?")) return Response.json(f.review)
    })
    mount(<FlashcardPage />, "/flashcard?corso=7&ripasso=1")
    const dialog = await screen.findByRole("dialog")
    expect(dialog.textContent).toContain(f.card.front)
    expect(dialog.textContent).not.toContain("Lezione #0")
  })
})

describe("Focus", () => {
  it.each([undefined, "esercizi:7:17"])("invalida il carico dopo uno stop focus rilevato (%s)", async (block_id) => {
    const active: FocusSession = { ...f.focus, block_id }
    backend((route) => {
      if (route === "GET /api/focus?limit=1") return Response.json({ sessions: [active] })
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(workloadKey, { courses: [], total_h: 0 })
    render(<QueryClientProvider client={client}><FocusWidget /></QueryClientProvider>)
    await waitFor(() => expect(screen.getByRole("button", { name: "Apri Pomodoro" }).textContent).toBe(" 23:00"))

    act(() => client.setQueryData(["study-focus"], {
      session: { ...active, status: "stopped", stopped_at: "2026-11-25T13:02:00Z" }, receivedAt: performance.now(),
    }))

    await waitFor(() => expect(client.getQueryState(workloadKey)?.isInvalidated).toBe(true))
  })

  it("ripristina dal server il tempo residuo e carica il riepilogo per giorno e corso", async () => {
    backend((route) => {
      if (route === "GET /api/focus?limit=1") return Response.json({ sessions: [f.focus] })
      if (route.startsWith("GET /api/focus/summary")) return Response.json(f.summary)
    })
    mount(<FocusWidget />)
    await waitFor(() => expect(screen.getByRole("button", { name: "Apri Pomodoro" }).textContent).toBe(" 23:00"))
    fireEvent.click(screen.getByRole("button", { name: "Apri Pomodoro" }))
    expect(await screen.findByText("7 min di focus · 3 min di pausa")).toBeDefined()
    expect(screen.getByRole("timer").textContent).toBe("23:00")
    await screen.findByRole("option", { name: f.course.fullname })
    fireEvent.change(screen.getByLabelText("Corso del riepilogo"), { target: { value: "7" } })
    fireEvent.change(screen.getByLabelText("Giorno del riepilogo"), { target: { value: "2026-11-24" } })
    await waitFor(() => expect(calls).toContainEqual({ route: "GET /api/focus/summary?course_id=7&day=2026-11-24", body: undefined }))
  })

  it("avvia un timer da un compito del piano e consente di terminarlo", async () => {
    let session: FocusSession | null = null
    const block_id = "esercizi:7:17"
    backend((route, body) => {
      if (route === "GET /api/focus?limit=1") return Response.json({ sessions: session ? [session] : [] })
      if (route.startsWith("GET /api/focus/summary")) return Response.json(f.summary)
      if (route === "GET /api/plan/workload") {
        const remaining = session?.status === "stopped" ? 74.07 : 74.1
        return Response.json({ courses: [{ ...algebraWorkload, restante_h: remaining }], total_h: remaining })
      }
      if (route === "POST /api/focus/start") {
        session = { ...f.focus, block_id: (body as { block_id: string }).block_id, actual_seconds: 0 }
        return Response.json(session, { status: 201 })
      }
      if (route === "POST /api/focus/6/stop" && session) {
        session = { ...session, status: "stopped", stopped_at: "2026-11-25T13:02:00Z", actual_seconds: 120 }
        return Response.json(session)
      }
    })
    mount(<><Piano /><FocusWidget /></>, "/piano")
    expect(await screen.findByText("74,1 h restanti in totale")).toBeDefined()
    act(() => useFocusDraft.getState().openFocus({ courseId: 7, task: f.focus.task, minutes: 25, blockId: block_id }))
    expect((await screen.findByLabelText("Compito") as HTMLInputElement).value).toBe(f.focus.task)
    await waitFor(() => expect((screen.getByRole("button", { name: "Avvia timer" }) as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByRole("button", { name: "Avvia timer" }))
    expect(await screen.findByRole("timer")).toBeDefined()
    await waitFor(() => expect((screen.getByRole("button", { name: "Termina sessione" }) as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(screen.getByRole("button", { name: "Termina sessione" }))
    await waitFor(() => expect(screen.queryByRole("timer")).toBeNull())
    expect(await screen.findByText("74,07 h restanti in totale")).toBeDefined()
    expect(calls).toContainEqual({ route: "POST /api/focus/start", body: { course_id: 7, task: f.focus.task, kind: "focus", planned_seconds: 1500, block_id } })
    expect(calls).toContainEqual({ route: "POST /api/focus/6/stop", body: undefined })
  })
})

describe("Impara, pannello lezione e stato", () => {
  function mountImpara() {
    return mount(<Routes><Route path="/impara/:topicId" element={<Impara />} /></Routes>, "/impara/17")
  }

  it("legge la lezione senza prepararla finché non viene richiesto", async () => {
    backend((route) => {
      if (route.endsWith("?prepare=false")) return Response.json(f.lessonMissing)
      if (route.endsWith("/lesson/prepare")) return Response.json({ ...f.lessonMissing, status: "in_coda" })
    })
    mountImpara()
    const prepare = await screen.findByRole("button", { name: "Prepara lezione con AI" })
    expect(calls.map(({ route }) => route)).toEqual(["GET /api/study/topics/17/lesson?prepare=false"])
    fireEvent.click(prepare)
    expect(await screen.findByText("Preparazione in corso…")).toBeDefined()
    expect(calls.map(({ route }) => route)).toContain("POST /api/study/topics/17/lesson/prepare")
  })

  it("rende il simulatore e la verifica e registra il completamento", async () => {
    backend((route) => {
      if (route.endsWith("?prepare=false")) return Response.json(f.lessonReady)
      if (route.endsWith("/lesson/done")) return Response.json({ ok: true })
    })
    mountImpara()
    expect(await screen.findByText("Griglia delle basi")).toBeDefined()
    expect((screen.getByRole("button", { name: "Vai al riepilogo" }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole("button", { name: "Due" }))
    expect(screen.getByText("Risposta corretta")).toBeDefined()
    fireEvent.click(screen.getByRole("button", { name: "Vai al riepilogo" }))
    fireEvent.click(screen.getByRole("button", { name: "Completa lezione" }))
    expect(await screen.findByText("Lezione completata.")).toBeDefined()
    expect(calls).toContainEqual({ route: "POST /api/study/topics/17/lesson/done", body: undefined })
  })

  it("legge appunti e tentativi, invia Falso come 0 e mostra la correzione reale", async () => {
    backend((route) => {
      if (route === "GET /api/lectures/9/topics") return Response.json(f.lectureTopics)
      if (route === "GET /api/lectures/9/notes") return Response.json(f.lectureNotes)
      if (route === "GET /api/lectures/9/quizzes") return Response.json(f.quizList)
      if (route === "GET /api/quizzes/11") return Response.json(f.quiz)
      if (route === "POST /api/quizzes/11/submit") return Response.json(f.correction)
    })
    mount(<LecturePanel lectureId={9} />)
    expect(await screen.findByText("Un sottospazio è chiuso per somma.")).toBeDefined()
    const quiz = await screen.findByRole("button", { name: /Quiz sulle basi/ })
    expect(calls.every(({ route }) => route.startsWith("GET "))).toBe(true)
    fireEvent.click(quiz)
    fireEvent.click(await screen.findByRole("radio", { name: "Falso" }))
    expect(screen.getByText(/· 1 \/ 2/)).toBeDefined()
    fireEvent.change(screen.getByLabelText("Risposta"), { target: { value: "Combinazioni lineari" } })
    fireEvent.click(screen.getByRole("button", { name: "Consegna quiz" }))
    expect(await screen.findByText("Punteggio 1,5 / 2")).toBeDefined()
    expect(screen.getByText("Specifica l’insieme dei vettori.")).toBeDefined()
    expect(calls).toContainEqual({ route: "POST /api/quizzes/11/submit", body: { answers: [0, "Combinazioni lineari"] } })
  })

  it("accoda gli appunti da un pulsante e rilegge quelli pronti al termine del lavoro", async () => {
    let generated = false
    backend((route) => {
      if (route === "GET /api/lectures/9/topics" || route === "GET /api/lectures/9/quizzes") return Response.json([])
      if (route === "GET /api/lectures/9/notes") return Response.json(generated ? f.lectureNotes : { exists: false })
      if (route === "POST /api/lectures/9/notes") return Response.json({ queued: [20] })
      if (route === "GET /api/ai/status") {
        generated = true
        return Response.json({ jobs: [{ id: 20, target_id: 9, kind: "lecture_notes", status: "fatto", message: null }], paused_reason: null })
      }
    })
    mount(<LecturePanel lectureId={9} />)
    await screen.findByText("Appunti ancora da generare.")
    expect(calls.some(({ route }) => route.startsWith("POST "))).toBe(false)
    fireEvent.click(screen.getByRole("button", { name: "Genera appunti AI" }))
    expect(await screen.findByText("Elaborazione completata.")).toBeDefined()
    expect(await screen.findByText("Un sottospazio è chiuso per somma.")).toBeDefined()
    expect(calls).toContainEqual({ route: "POST /api/lectures/9/notes", body: undefined })
  })

  it("mostra errori provider, login, ultimo sync e spazio Restic dalla risposta", async () => {
    backend((route) => route === "GET /api/system/status" ? Response.json(f.system) : undefined)
    mount(<SystemStatusPanel />)
    expect(await screen.findByText("Verifica l’abbonamento Claude.")).toBeDefined()
    expect(screen.getByText("Accesso scaduto")).toBeDefined()
    expect(screen.getByText("2 file nuovi · 1 aggiornati · 0 errori")).toBeDefined()
    expect(screen.getByText(/Repository 1 GiB · 2 GiB liberi/)).toBeDefined()
    expect(calls).toEqual([{ route: "GET /api/system/status", body: undefined }])
  })
})
