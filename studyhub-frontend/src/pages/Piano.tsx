import { useCallback, useEffect, useRef, useState, type FormEvent } from "react"
import { Link, useLocation } from "react-router-dom"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { ChevronLeft, ChevronRight } from "lucide-react"
import { api } from "@/lib/api"
import { studyApi, workloadKey, type Appello, type Availability, type CourseWorkload, type ExamInput, type ScheduledPlan, type WorkloadEdit } from "@/lib/api-study"
import { formatStudyDate, scheduledDay, scheduledExams, scheduledPlanKey, shiftStudyDate, useScheduledPlan, useStudyPlan } from "@/lib/study-navigation"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Card, CardHeader, CardContent, CardTitle } from "@/components/ui/card"
import { PlanBlockRow } from "@/components/study/PlanBlockRow"
import { CoursePicker, Field, StudyError, studyMuted } from "@/components/study/StudyFields"
import type { Course } from "@/types"

const WEEKDAYS = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]
const hours = new Intl.NumberFormat("it-IT", { maximumFractionDigits: 2 })
const PREP_SAVE_DELAY = 300

function StudiedTopics({ courseId }: { courseId: number }) {
  const client = useQueryClient()
  const queryKey = ["study-topic-coverage", courseId]
  const topics = useQuery({ queryKey, queryFn: () => studyApi.topicCoverage(courseId) })
  const save = useMutation({
    mutationFn: ({ id, covered }: { id: number; covered: boolean }) => studyApi.setTopicCoverage(id, covered),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey }),
        client.invalidateQueries({ queryKey: workloadKey }),
        client.invalidateQueries({ queryKey: scheduledPlanKey }),
      ])
    },
  })

  return (
    <div className="mt-2 space-y-2">
      <StudyError error={topics.error || save.error} />
      {topics.isPending && <p className={studyMuted}>Caricamento argomenti…</p>}
      {topics.data?.length === 0 && <p className={studyMuted}>Nessun argomento disponibile.</p>}
      {topics.data && topics.data.length > 0 && (
        <ul className="max-h-80 space-y-2 overflow-y-auto rounded-lg border border-neutral-200 p-3 text-sm dark:border-neutral-800">
          {topics.data.map((topic) => (
            <li key={topic.id}>
              <label className="flex items-start gap-2">
                <input type="checkbox" className="mt-0.5 size-4 shrink-0 accent-current"
                  checked={topic.auto || topic.manual || Boolean(topic.test)} disabled={topic.auto || topic.test || save.isPending}
                  onChange={(event) => save.mutate({ id: topic.id, covered: event.currentTarget.checked })} />
                <span className="min-w-0 break-words">
                  {topic.name}{topic.auto && <span className={studyMuted}> · dai tuoi appunti</span>}
                  {topic.test && <span className={studyMuted}> · dal test di livello</span>}
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function WorkloadRow({ course }: { course: CourseWorkload }) {
  const client = useQueryClient()
  const notes = course.appunti
  const [cfu, setCfu] = useState<string>()
  const [prep, setPrep] = useState<WorkloadEdit>()
  const [topicsOpen, setTopicsOpen] = useState(false)
  const pendingPrep = useRef<WorkloadEdit | undefined>(undefined)
  const prepTimer = useRef<number | undefined>(undefined)
  const pointer = useRef<number | null>(null)
  const save = useMutation({
    mutationFn: (body: WorkloadEdit) => studyApi.saveWorkload(course.course_id, body),
    scope: { id: `workload-${course.course_id}` },
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: workloadKey }),
        client.invalidateQueries({ queryKey: scheduledPlanKey }),
      ])
    },
    onSettled: (_, error, body) => {
      if (!error && body.cfu !== undefined) setCfu(undefined)
      if (body.prep_percent !== undefined) setPrep((current) => current === body ? undefined : current)
    },
  })
  const { isPending, mutate } = save

  function saveCfu(confirm = false) {
    const value = Number(cfu ?? course.cfu)
    if (!Number.isInteger(value) || value < 1 || value > 30) return
    if (value !== course.cfu || (confirm && !course.cfu_confermati)) save.mutate({ cfu: value })
    else setCfu(undefined)
  }

  const savePrep = useCallback(() => {
    window.clearTimeout(prepTimer.current)
    const body = pendingPrep.current
    if (!body) return
    pendingPrep.current = undefined
    if (!isPending && body.prep_percent === course.prep && course.prep_dichiarata) setPrep(undefined)
    else mutate(body)
  }, [course.prep, course.prep_dichiarata, isPending, mutate])

  useEffect(() => {
    function release(event: PointerEvent) {
      if (pointer.current === null || event.pointerId !== pointer.current) return
      pointer.current = null
      savePrep()
    }
    window.addEventListener("pointerup", release)
    window.addEventListener("pointercancel", release)
    return () => {
      window.removeEventListener("pointerup", release)
      window.removeEventListener("pointercancel", release)
    }
  }, [savePrep])

  useEffect(() => () => window.clearTimeout(prepTimer.current), [])

  return (
    <li className="grid items-center gap-3 border-b border-neutral-200 py-3 last:border-b-0 sm:grid-cols-[1fr_auto_1fr_auto] dark:border-neutral-800">
      <div>
        <p className="font-medium">{course.nome}</p>
        <p className={studyMuted}>{course.esame ? formatStudyDate(course.esame) : "Appello da fissare"}</p>
        {notes?.documenti > 0 && <p className={studyMuted}>Dai tuoi appunti: {notes.argomenti_coperti} {notes.argomenti_coperti === 1 ? "argomento" : "argomenti"}, {notes.pagine} {notes.pagine === 1 ? "pagina" : "pagine"}</p>}
      </div>
      <div className="flex items-end gap-2">
        <Field name={course.cfu_confermati ? "CFU" : "CFU stimati"}>
          <Input aria-label={`CFU di ${course.nome}`} className="w-24" type="number" min={1} max={30} step={1}
            value={cfu ?? course.cfu} disabled={save.isPending} onChange={(event) => setCfu(event.target.value)}
            onBlur={() => saveCfu()} onKeyDown={(event) => { if (event.key === "Enter") event.currentTarget.blur() }} />
        </Field>
        {!course.cfu_confermati && <Button variant="outline" type="button" disabled={save.isPending}
          aria-label={`Conferma CFU di ${course.nome}`} onClick={() => saveCfu(true)}>Conferma</Button>}
        {(course.cfu > 6 || (course.cfu_sessione ?? course.cfu) < course.cfu) && <label className={`flex items-center gap-1 pb-2 ${studyMuted}`}
          title="Esame annuale: in questa sessione si prepara solo il parziale (metà dei CFU)">
          <input type="checkbox" aria-label={`Solo parziale · ${course.nome}`} disabled={save.isPending}
            checked={(course.cfu_sessione ?? course.cfu) < course.cfu}
            onChange={(event) => save.mutate({ cfu_sessione: event.currentTarget.checked ? Math.ceil(course.cfu / 2) : 0 })} />
          Solo parziale
        </label>}
      </div>
      <Field name={`Già preparato · ${hours.format(prep?.prep_percent ?? course.prep)}%${course.prep_dichiarata ? "" : " (stimato)"}`}>
        <input aria-label={`Già preparato · ${course.nome}`} className="w-full accent-current" type="range"
          min={0} max={100} step={course.prep_dichiarata && course.prep % 5 !== 0 ? 1 : 5}
          value={prep?.prep_percent ?? course.prep}
          onChange={(event) => {
            const body = { prep_percent: event.currentTarget.valueAsNumber }
            pendingPrep.current = body
            setPrep(body)
          }}
          onPointerDown={(event) => {
            if (pointer.current !== null || event.button > 0) return
            window.clearTimeout(prepTimer.current)
            pointer.current = event.pointerId
          }}
          onKeyDown={() => window.clearTimeout(prepTimer.current)}
          onKeyUp={() => {
            if (!pendingPrep.current || pointer.current !== null) return
            window.clearTimeout(prepTimer.current)
            prepTimer.current = window.setTimeout(savePrep, PREP_SAVE_DELAY)
          }}
          onBlur={() => { if (pointer.current === null) savePrep() }} />
      </Field>
      <p className="font-medium tabular-nums">{hours.format(course.restante_h)} h restanti</p>
      <details className="sm:col-span-full" onToggle={(event) => setTopicsOpen(event.currentTarget.open)}>
        <summary className="cursor-pointer text-sm underline underline-offset-2">Argomenti già studiati</summary>
        {topicsOpen && <StudiedTopics courseId={course.course_id} />}
      </details>
      <Button asChild size="sm" variant="outline" className="w-fit sm:col-span-full">
        <Link to={`/test-di-livello/${course.course_id}`}>Test di livello</Link>
      </Button>
      <StudyError error={save.error} />
    </li>
  )
}

function WorkloadCard({ plan }: { plan?: ScheduledPlan }) {
  const workload = useQuery({ queryKey: workloadKey, queryFn: studyApi.workload, refetchOnMount: "always" })
  const data = workload.data
  const lastExam = data?.courses.flatMap((course) => course.esame ? [course.esame] : []).sort().at(-1)
  const capacityDays = plan ? Object.keys(plan.capacity)
    .filter((day) => day >= plan.today && (!lastExam || day < lastExam)).sort() : []
  const capacity = capacityDays.reduce((minutes, day) => minutes + (plan?.capacity[day]?.cap ?? 0), 0)
  const lastDay = capacityDays.at(-1)
  return (
    <Card>
      <CardHeader><CardTitle>Carico per esame</CardTitle></CardHeader>
      <CardContent>
        <StudyError error={workload.error} />
        {workload.isPending && <p className={studyMuted}>Caricamento carico…</p>}
        {data && (data.courses.length ? <>
          <ul>{data.courses.map((course) => <WorkloadRow key={course.course_id} course={course} />)}</ul>
          <p className="mt-4 text-sm">
            <strong>{hours.format(data.total_h)} h restanti in totale</strong>
            {lastDay && ` · ${hours.format(capacity / 60)} h disponibili nel piano fino al ${formatStudyDate(lastDay)}`}
          </p>
        </> : <p className={studyMuted}>Nessun corso attivo.</p>)}
      </CardContent>
    </Card>
  )
}

function AvailabilityForm({ initial }: { initial: Availability }) {
  const client = useQueryClient()
  const [draft, setDraft] = useState(initial)
  const [dayOff, setDayOff] = useState("")
  const save = useMutation({
    mutationFn: studyApi.saveAvailability,
    onSuccess: (saved) => {
      client.setQueryData(["study-availability"], saved)
      return client.invalidateQueries({ queryKey: scheduledPlanKey })
    },
  })
  return (
    <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); save.mutate(draft) }}>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 xl:grid-cols-7">
        {WEEKDAYS.map((day, index) => (
          <Field key={day} name={day}>
            <Input type="number" min={0} max={24} step="any" value={draft.hours_by_weekday[index] ?? ""} onChange={(e) => {
              const hours = e.target.valueAsNumber
              save.reset()
              setDraft({ ...draft, hours_by_weekday: draft.hours_by_weekday.map((value, i) => i === index ? (Number.isNaN(hours) ? 0 : hours) : value) })
            }} />
          </Field>
        ))}
      </div>
      <div className="flex flex-wrap items-end gap-2">
        <Field name="Giorno libero"><Input type="date" value={dayOff} onChange={(e) => setDayOff(e.target.value)} /></Field>
        <Button type="button" variant="outline" disabled={!dayOff || draft.days_off.includes(dayOff)} onClick={() => {
          save.reset()
          setDraft({ ...draft, days_off: [...draft.days_off, dayOff].sort() })
          setDayOff("")
        }}>Aggiungi giorno libero</Button>
      </div>
      {draft.days_off.length > 0 && <ul className="flex flex-wrap gap-2">{draft.days_off.map((day) => (
        <li key={day}><Button type="button" size="sm" variant="outline" aria-label={`Rimuovi giorno libero ${formatStudyDate(day)}`} onClick={() => {
          save.reset()
          setDraft({ ...draft, days_off: draft.days_off.filter((value) => value !== day) })
        }}>{formatStudyDate(day)} ×</Button></li>
      ))}</ul>}
      <StudyError error={save.error} />
      <div className="flex items-center gap-3">
        <Button disabled={save.isPending}>Salva disponibilità</Button>
        {save.isSuccess && <p role="status" className={studyMuted}>Disponibilità salvata.</p>}
      </div>
    </form>
  )
}

function ExamForm({ exam, courses, today, close, refresh }: {
  exam?: Appello; courses: Course[]; today?: string; close: () => void; refresh: () => Promise<unknown>
}) {
  const [courseId, setCourseId] = useState<number | undefined>(exam?.course_id)
  const [date, setDate] = useState(exam?.date ?? "")
  const [kind, setKind] = useState(exam?.kind ?? "scritto")
  const [note, setNote] = useState(exam?.note ?? "")
  const save = useMutation({
    mutationFn: (body: ExamInput) => exam ? studyApi.updateExam(exam.id, body) : studyApi.createExam(body),
    onSuccess: async () => { await refresh(); close() },
    onError: () => refresh(),
  })
  function submit(event: FormEvent) {
    event.preventDefault()
    if (courseId) save.mutate({ course_id: courseId, date, kind: kind.trim(), note: note.trim() || null })
  }
  return (
    <form className="space-y-3 rounded-xl border border-neutral-200 p-4 dark:border-neutral-800" onSubmit={submit}>
      <h3 className="font-medium">{exam ? "Modifica appello" : "Nuovo appello"}</h3>
      <fieldset disabled={save.isPending} className="grid gap-3 sm:grid-cols-2">
        <Field name="Corso dell’appello"><CoursePicker required courses={courses} value={courseId} onChange={setCourseId} /></Field>
        <Field name="Data dell’appello"><Input type="date" required min={today} value={date} onChange={(e) => setDate(e.target.value)} /></Field>
        <Field name="Tipo di appello"><Input required list="tipi-appello" value={kind} onChange={(e) => setKind(e.target.value)} /><datalist id="tipi-appello"><option value="scritto" /><option value="orale" /><option value="scritto e orale" /></datalist></Field>
        <Field name="Nota sull’appello"><Input value={note} onChange={(e) => setNote(e.target.value)} /></Field>
      </fieldset>
      <StudyError error={save.error} />
      <div className="flex flex-wrap gap-2">
        <Button disabled={save.isPending || !courseId || !date || !kind.trim()}>Salva appello</Button>
        <Button type="button" variant="ghost" disabled={save.isPending} onClick={close}>Annulla</Button>
      </div>
    </form>
  )
}

export function Piano() {
  const client = useQueryClient()
  const { hash } = useLocation()
  const { missedDay, setMissedDay } = useStudyPlan()
  const [start, setStart] = useState<string>()
  const [editing, setEditing] = useState<Appello | "new" | null>(null)
  const [deleting, setDeleting] = useState<number | null>(null)
  const courses = useQuery({ queryKey: ["courses"], queryFn: api.getCourses })
  const week = useScheduledPlan(start)
  const availability = useQuery({ queryKey: ["study-availability"], queryFn: studyApi.availability })
  const data = week.data
  const today = data?.today
  const weekStart = start ?? today
  const days = data && weekStart ? Array.from({ length: 7 }, (_, i) => scheduledDay(data, shiftStudyDate(weekStart, i))) : []
  const exams = data ? scheduledExams(data) : []
  useEffect(() => {
    if (hash === "#appelli" && today) document.getElementById("appelli")?.scrollIntoView?.({ block: "start" })
  }, [hash, today])

  function refreshExams() {
    return Promise.all([
      client.invalidateQueries({ queryKey: scheduledPlanKey }),
      client.invalidateQueries({ queryKey: workloadKey }),
      client.invalidateQueries({ queryKey: ["plan"] }),
      client.invalidateQueries({ queryKey: ["study"] }),
      client.invalidateQueries({ queryKey: ["studyCourses"] }),
    ])
  }
  const remove = useMutation({
    mutationFn: studyApi.deleteExam,
    onSuccess: async () => { await refreshExams(); setDeleting(null) },
  })
  const skip = useMutation({
    mutationFn: studyApi.skipDay,
    onSuccess: (_, day) => {
      setMissedDay(day)
      setStart(undefined)
    },
  })

  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <h1 className="text-3xl font-semibold tracking-tight">Piano</h1>
      <WorkloadCard plan={data} />
      <Card>
        <CardHeader className="gap-3">
          <CardTitle>Settimana di studio</CardTitle>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="icon" aria-label="Settimana precedente" disabled={!data || skip.isPending} onClick={() => weekStart && setStart(shiftStudyDate(weekStart, -7))}><ChevronLeft className="size-4" /></Button>
            <Button variant="outline" size="icon" aria-label="Settimana successiva" disabled={!data || skip.isPending} onClick={() => weekStart && setStart(shiftStudyDate(weekStart, 7))}><ChevronRight className="size-4" /></Button>
            {start && <Button variant="ghost" onClick={() => setStart(undefined)}>Torna a oggi</Button>}
            <Button variant="outline" className="sm:ml-auto" disabled={!today || skip.isPending || missedDay === today} onClick={() => today && skip.mutate(today)}>Ho saltato oggi</Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          <StudyError error={week.error || skip.error} />
          {week.isPending && <p className={studyMuted}>Caricamento settimana…</p>}
          {data?.stale && <p className={studyMuted}>Piano del Brain non aggiornato.</p>}
          {data?.changes?.length ? (
            <div className="rounded-lg bg-neutral-100 p-3 text-sm dark:bg-neutral-800">
              <h3 className="font-medium">Attività spostate</h3>
              <ul className="mt-2 space-y-1">
                {data.changes.map((change) => <li key={change.block_id}>{change.title} · {change.course} ({change.minutes} min) · {change.to_day ? `Nuova data: ${formatStudyDate(change.to_day)}` : "Nessuno spazio prima dell’appello"}</li>)}
              </ul>
            </div>
          ) : missedDay === today && today && <p role="status" className={studyMuted}>Giornata segnalata al Brain.</p>}
          {days.map((day) => (
            <section key={day.day} className="rounded-xl border border-neutral-200 p-3 dark:border-neutral-800">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="font-medium capitalize">{formatStudyDate(day.day)}{day.day === today && " · Oggi"}</h3>
                {day.capacity && <p className={studyMuted}>{day.capacity.used} / {day.capacity.cap} min</p>}
              </div>
              {day.blocks.length ? <ul className="mt-2">{day.blocks.map((block) => <PlanBlockRow key={block.id} block={block} />)}</ul> : <p className={studyMuted}>Nessuna attività in programma.</p>}
            </section>
          ))}
          {data?.unscheduled.length ? (
            <details className="rounded-xl border border-neutral-200 p-3 dark:border-neutral-800">
              <summary className="cursor-pointer text-sm font-medium">Non ci sta ({data.unscheduled.length})</summary>
              <ul className="mt-2 space-y-2 text-sm">{data.unscheduled.map((item, index) => (
                <li key={`${item.item_id}:${index}`}>
                  <p className="font-medium">{item.course}{item.title && ` · ${item.title}`} · {item.minutes} min</p>
                  <p className={studyMuted}>{item.reason}{item.due && ` · Entro ${formatStudyDate(item.due)}`}</p>
                </li>
              ))}</ul>
            </details>
          ) : null}
        </CardContent>
      </Card>

      <Card id="appelli" className="scroll-mt-20">
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
          <CardTitle>Appelli</CardTitle>
          <Button size="sm" disabled={!!editing} onClick={() => setEditing("new")}>Aggiungi appello</Button>
        </CardHeader>
        <CardContent className="space-y-3">
          <StudyError error={courses.error || remove.error} />
          {editing && <ExamForm key={editing === "new" ? "new" : editing.id} exam={editing === "new" ? undefined : editing} courses={courses.data ?? []} today={today} close={() => setEditing(null)} refresh={refreshExams} />}
          {data && exams.length === 0 && <p className={studyMuted}>Nessun appello in calendario.</p>}
          {exams.map(({ local: exam, course, course_id, date, provisional }) => (
            <div key={exam?.id ?? `${course_id}:${date}`} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-neutral-200 p-3 dark:border-neutral-800">
              <div className="min-w-0 break-words">
                <p className="font-medium">{course}</p>
                <p className={studyMuted}>{formatStudyDate(date)} · {provisional ? "Provvisorio" : "Appello ufficiale"}{exam && ` · ${exam.kind}`}{exam?.note && !provisional && ` · ${exam.note}`}</p>
              </div>
              {exam && <div className="flex flex-wrap gap-2">
                {deleting === exam.id ? <>
                  <Button size="sm" variant="destructive" disabled={remove.isPending} onClick={() => remove.mutate(exam.id)}>Conferma eliminazione</Button>
                  <Button size="sm" variant="ghost" disabled={remove.isPending} onClick={() => { remove.reset(); setDeleting(null) }}>Annulla</Button>
                </> : <>
                  <Button size="sm" variant="outline" disabled={!!editing || deleting !== null} onClick={() => setEditing(exam)}>Modifica</Button>
                  <Button size="sm" variant="ghost" disabled={!!editing || deleting !== null} onClick={() => setDeleting(exam.id)}>Elimina</Button>
                </>}
              </div>}
            </div>
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>Disponibilità settimanale</CardTitle><p className={studyMuted}>Ore di studio per giorno</p></CardHeader>
        <CardContent>
          <StudyError error={availability.error} />
          {availability.isPending && <p className={studyMuted}>Caricamento disponibilità…</p>}
          {availability.data && <AvailabilityForm initial={availability.data} />}
        </CardContent>
      </Card>
    </div>
  )
}
