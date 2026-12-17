import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import React from "react"
import { FlashcardReviewModal } from "../FlashcardReviewModal"
import type { Flashcard } from "@/types"

// Mock api
vi.mock("@/lib/api", () => ({
  api: {
    reviewFlashcard: vi.fn(async (_id: number, rating: number) => ({ rating, state: 1, due: "" })),
  },
}))

const mockCards: Flashcard[] = [
  {
    id: 101,
    lecture_id: 1,
    fronte: "Qual è la definizione di limite?",
    retro: "Per ogni $\\epsilon > 0$ esiste un $\\delta > 0$...",
    due_date: "2026-11-18",
    interval: 1,
    ease_factor: 2500,
    reps: 0,
  },
  {
    id: 102,
    lecture_id: 1,
    fronte: "Teorema di Weierstrass",
    retro: "Una funzione continua su un compatto ammette max e min assoluti.",
    due_date: "2026-11-18",
    interval: 2,
    ease_factor: 2500,
    reps: 1,
  },
]

describe("FlashcardReviewModal Component", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("does not render when isOpen is false", () => {
    const { container } = render(
      <FlashcardReviewModal isOpen={false} onClose={vi.fn()} cards={mockCards} />
    )
    expect(container.firstChild).toBeNull()
  })

  it("renders the first card front when open", () => {
    render(<FlashcardReviewModal isOpen={true} onClose={vi.fn()} cards={mockCards} />)

    expect(screen.getByText(/Qual è la definizione di limite\?/i)).toBeDefined()
    expect(screen.getByText(/Mostra risposta/i)).toBeDefined()
    expect(screen.getByText(/Ripasso FSRS a Flusso Continuo/i)).toBeDefined()
  })

  it("flips card when clicking 'Mostra risposta' and reveals rating buttons", () => {
    render(<FlashcardReviewModal isOpen={true} onClose={vi.fn()} cards={mockCards} />)

    const flipBtn = screen.getByText(/Mostra risposta/i)
    fireEvent.click(flipBtn)

    // Now rating buttons 1-4 are present
    expect(screen.getByText(/Di nuovo/i)).toBeDefined()
    expect(screen.getByText(/Difficile/i)).toBeDefined()
    expect(screen.getByText(/Bene/i)).toBeDefined()
    expect(screen.getByText(/Facile/i)).toBeDefined()
  })

  it("continuous flow FSRS: rating 1 moves card to the back of the queue", async () => {
    const { api } = await import("@/lib/api")
    render(<FlashcardReviewModal isOpen={true} onClose={vi.fn()} cards={mockCards} />)

    // Flip card
    fireEvent.click(screen.getByText(/Mostra risposta/i))

    // Press rating 1 (Di nuovo)
    const againBtn = screen.getByText(/Di nuovo/i)
    fireEvent.click(againBtn)

    expect(api.reviewFlashcard).toHaveBeenCalledWith(101, 1, expect.any(String))

    // Second card should now be displayed
    expect(await screen.findByText(/Teorema di Weierstrass/i)).toBeDefined()

    // Flip second card
    fireEvent.click(screen.getByText(/Mostra risposta/i))

    // Rate second card as Good (3)
    fireEvent.click(screen.getByText(/Bene/i))
    expect(api.reviewFlashcard).toHaveBeenCalledWith(102, 3, expect.any(String))

    // Card 101 should reappear because it was re-queued!
    expect(await screen.findByText(/Qual è la definizione di limite\?/i)).toBeDefined()
  })

  it("completes session and shows completion screen when all cards are rated >= 2", async () => {
    render(<FlashcardReviewModal isOpen={true} onClose={vi.fn()} cards={[mockCards[0]]} />)

    // Flip
    fireEvent.click(screen.getByText(/Mostra risposta/i))

    // Rate Good (3)
    fireEvent.click(screen.getByText(/Bene/i))

    // Completion screen
    expect(await screen.findByText(/Sessione completata!/i)).toBeDefined()
    expect(screen.getByText(/Chiudi sessione/i)).toBeDefined()
  })
  it.each(["Escape", "Chiudi ripasso"])("permette di uscire con %s durante il salvataggio", async (action) => {
    const { api } = await import("@/lib/api")
    vi.mocked(api.reviewFlashcard).mockReturnValueOnce(new Promise(() => {}))
    const close = vi.fn()
    render(<FlashcardReviewModal isOpen onClose={close} cards={mockCards} />)
    fireEvent.click(screen.getByText(/Mostra risposta/i))
    fireEvent.click(screen.getByText("Bene"))
    expect(screen.getByRole("status")).toBeDefined()
    if (action === "Escape") fireEvent.keyDown(window, { key: "Escape" })
    else fireEvent.click(screen.getByRole("button", { name: action }))
    expect(screen.getByText(/ultimo voto non è confermato/)).toBeDefined()
    fireEvent.click(screen.getByRole("button", { name: "Esci comunque" }))
    expect(close).toHaveBeenCalledOnce()
  })

  it("mantiene la carta dopo un errore e ignora voti doppi durante il salvataggio", async () => {
    const { api } = await import("@/lib/api")
    vi.mocked(api.reviewFlashcard).mockRejectedValueOnce(new Error("offline"))
    const finish = vi.fn()
    render(<FlashcardReviewModal isOpen onClose={vi.fn()} cards={[mockCards[0]]} onSessionComplete={finish} />)
    fireEvent.click(screen.getByText(/Mostra risposta/i))
    fireEvent.click(screen.getByText(/Bene/i))
    fireEvent.keyDown(window, { key: "3" })
    expect(await screen.findByRole("alert")).toBeDefined()
    expect(api.reviewFlashcard).toHaveBeenCalledTimes(1)
    expect(finish).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText(/Bene/i))
    expect(await screen.findByText(/Sessione completata!/i)).toBeDefined()
    // La callback parte in un effetto dopo il render: attesa esplicita (prima falliva a caso nella suite completa).
    await waitFor(() => expect(finish).toHaveBeenCalledTimes(1))
  })

  it("riusa il tentativo dopo una risposta persa e lo cambia quando la stessa carta ricompare", async () => {
    const { api } = await import("@/lib/api")
    const review = vi.mocked(api.reviewFlashcard)
    review.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ rating: 1, state: 1, due: "" })
    render(<FlashcardReviewModal isOpen onClose={vi.fn()} cards={[mockCards[0]]} />)
    fireEvent.click(screen.getByText(/Mostra risposta/i))
    fireEvent.click(screen.getByText("Di nuovo"))
    await screen.findByRole("alert")
    fireEvent.click(screen.getByText("Bene"))
    // Il server aveva registrato "Di nuovo", quindi la carta resta in coda.
    fireEvent.click(await screen.findByText(/Mostra risposta/i))
    fireEvent.click(screen.getByText("Bene"))
    await screen.findByText("Sessione completata!")
    const ids = review.mock.calls.map(call => call[2])
    expect(ids[0]).toMatch(/^[a-f0-9]{32}$/)
    expect(ids[1]).toBe(ids[0])
    expect(ids[2]).not.toBe(ids[0])
  })
})
