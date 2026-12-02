import { create } from "zustand"
import { persist } from "zustand/middleware"
import { useQuery } from "@tanstack/react-query"
import { studyApi, type BlockKind, type PlanBlock, type ScheduledPlan, type Source } from "@/lib/api-study"
import { documentHref } from "@/lib/documents"

export const blockLabels: Record<BlockKind, string> = {
  theory: "Lettura appunti",
  exercises: "Esercizi",
  simulation: "Simulazione",
  fsrs: "Ripasso flashcard",
}

export function blockHref(block: PlanBlock) {
  const course = `/corsi/${block.course_id}`
  switch (block.kind) {
    case "theory":
      return block.topic_id ? `/impara/${block.topic_id}?lettura=appunti` : `${course}?tab=lezioni`
    case "exercises":
      return `/studio/${block.course_id}?duration=${block.minutes <= 25 ? 25 : block.minutes <= 45 ? 45 : 90}${block.topic_id ? `&topic=${block.topic_id}` : ""}`
    case "simulation":
      return `${course}?tab=esame#simulazioni`
    case "fsrs":
      return `/flashcard?corso=${block.course_id}&ripasso=1`
  }
}

export function studySource(courseId: number, source: Source, seconds?: number | null) {
  if (source.lecture_id) return `/corsi/${courseId}?lezione=${source.lecture_id}${seconds != null ? `&t=${seconds}` : ""}`
  if (source.doc_id) return documentHref(source.doc_id, source.page)
  return null
}

export interface SourceDraft {
  lecture: string
  seconds: string
  document: string
  page: string
}

export function sourceDraft(source?: Source, seconds?: number | null): SourceDraft {
  return {
    lecture: String(source?.lecture_id ?? ""),
    seconds: String(seconds ?? ""),
    document: String(source?.doc_id ?? ""),
    page: String(source?.page ?? ""),
  }
}

export function sourcePayload(draft: SourceDraft) {
  return {
    lecture_id: draft.lecture ? Number(draft.lecture) : null,
    timestamp_s: draft.lecture && draft.seconds !== "" ? Number(draft.seconds) : null,
    doc_id: draft.document ? Number(draft.document) : null,
    page: draft.document && draft.page ? Number(draft.page) : null,
  }
}

export function formatStudyDate(day: string) {
  return new Intl.DateTimeFormat("it-IT", { weekday: "short", day: "numeric", month: "short" })
    .format(new Date(`${day}T12:00:00`))
}

export function shiftStudyDate(day: string, offset: number) {
  const date = new Date(`${day}T12:00:00Z`)
  date.setUTCDate(date.getUTCDate() + offset)
  return date.toISOString().slice(0, 10)
}

export const scheduledPlanKey = ["study-scheduled"] as const

export function useScheduledPlan(start?: string) {
  const missedDay = useStudyPlan((state) => state.missedDay)
  return useQuery({
    queryKey: [...scheduledPlanKey, start, missedDay],
    queryFn: () => studyApi.scheduled(start, missedDay),
    refetchInterval: 60_000,
  })
}

export function scheduledDay(plan: ScheduledPlan, day: string) {
  const blocks = plan.blocks.filter((block) => block.date === day)
    .sort((a, b) => (a.start ?? "").localeCompare(b.start ?? ""))
  return { day, blocks, capacity: plan.capacity[day] }
}

export function scheduledExams(plan: ScheduledPlan) {
  const key = (exam: { course_id: number; date: string }) => `${exam.course_id}:${exam.date}`
  const localKeys = new Set(plan.local_exams.map(key))
  const local = plan.local_exams.map((exam) => ({
    course: exam.course, date: exam.date, course_id: exam.course_id, local: exam,
    provisional: exam.note?.trim().toLowerCase() === "obiettivo provvisorio",
  }))
  const remote = plan.exams.filter((exam) => !localKeys.has(key(exam))).map((exam) => ({
    course: exam.course, date: exam.date, course_id: exam.course_id, local: undefined,
    provisional: exam.kind === "obiettivo",
  }))
  return [...local, ...remote].sort((a, b) => a.date.localeCompare(b.date))
}

export const useStudyPlan = create<{ missedDay?: string; setMissedDay: (day: string) => void }>()(
  persist((set) => ({ setMissedDay: (missedDay) => set({ missedDay }) }), { name: "studyhub-plan" }),
)

interface FocusDraft {
  courseId: number
  task?: string
  minutes?: number
  blockId?: string
}

export const useFocusDraft = create<{
  draft: FocusDraft | null
  openFocus: (draft: FocusDraft) => void
}>((set) => ({ draft: null, openFocus: (draft) => set({ draft }) }))
