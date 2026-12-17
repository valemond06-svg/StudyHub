import { useEffect, useMemo, useRef, useState } from "react"
import { Link, useParams } from "react-router-dom"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { studyApi } from "@/lib/api-study"
import { scheduledPlanKey } from "@/lib/study-navigation"
import {
  ArrowLeft, ArrowRight, BookOpen, Check, ChevronRight, Clapperboard, Headphones, Lightbulb, Loader2,
  NotebookPen, Pause, Play, RotateCcw, Sparkles, Target, Volume2, X,
} from "lucide-react"
import { api, describeError, type GuidedCheckWorkResult, type GuidedLesson, type GuidedMoment } from "@/lib/api"
import { toLectureMedia, formatTime } from "@/lib/lecture-media"
import { PhotoUpload } from "@/components/camera/PhotoUpload"
import { Badge, type BadgeProps } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import { MathMarkdown } from "@/components/ui/math-markdown"
import { cn } from "@/lib/utils"

type Fase = "prof" | "semplice" | "lavagna" | "quaderno" | "verifica"
const FASI: { id: Fase; label: string; icon: typeof Play }[] = [
  { id: "prof", label: "Il prof", icon: Clapperboard },
  { id: "semplice", label: "In parole semplici", icon: Lightbulb },
  { id: "lavagna", label: "Lavagna", icon: Sparkles },
  { id: "quaderno", label: "Quaderno", icon: NotebookPen },
  { id: "verifica", label: "Verifica", icon: Target },
]

const mediaUrl = (lectureId: number, rel?: string) => (rel ? `/media/${lectureId}/${rel}` : null)

/** Un solo audio alla volta in tutta la pagina. */
function useVoce() {
  const ref = useRef<HTMLAudioElement | null>(null)
  const [playing, setPlaying] = useState<string | null>(null)
  const stop = () => { ref.current?.pause(); setPlaying(null) }
  const play = (url: string | null, onEnd?: () => void) => {
    if (!url) { onEnd?.(); return }
    ref.current?.pause()
    const a = new Audio(url)
    ref.current = a
    setPlaying(url)
    a.onended = () => { setPlaying(null); onEnd?.() }
    a.play().catch(() => setPlaying(null))
  }
  useEffect(() => () => ref.current?.pause(), [])
  return { play, stop, playing }
}

function VoiceButton({ url, voce, label = "Ascolta" }: { url: string | null; voce: ReturnType<typeof useVoce>; label?: string }) {
  if (!url) return null
  const on = voce.playing === url
  return (
    <Button variant="outline" size="sm" onClick={() => (on ? voce.stop() : voce.play(url))}>
      {on ? <Pause className="mr-1 h-4 w-4" /> : <Volume2 className="mr-1 h-4 w-4" />}
      {on ? "Pausa" : label}
    </Button>
  )
}

/** Spezzone della registrazione: parte da inizio_s e si ferma a fine_s. */
function Spezzone({ src, start, end }: { src: string | null; start: number; end: number }) {
  const ref = useRef<HTMLVideoElement>(null)
  const [t, setT] = useState(start)
  useEffect(() => {
    const v = ref.current
    if (!v) return
    const seek = () => { v.currentTime = start }
    if (v.readyState >= 1) seek(); else v.addEventListener("loadedmetadata", seek, { once: true })
    setT(start)
  }, [src, start])
  if (!src) return <p className="text-sm text-muted-foreground">Video di questa lezione non disponibile (Google Drive avviato?).</p>
  const pct = Math.min(100, Math.max(0, ((t - start) / Math.max(1, end - start)) * 100))
  return (
    <div className="space-y-2">
      <video
        ref={ref} src={src} controls preload="metadata" className="aspect-video w-full rounded-lg bg-black"
        onTimeUpdate={(e) => {
          const v = e.currentTarget
          setT(v.currentTime)
          if (v.currentTime >= end) v.pause()
        }}
      />
      <div className="flex items-center gap-3 text-xs text-muted-foreground">
        <span>▶ {formatTime(start)} → {formatTime(end)} · {Math.round((end - start) / 60)} min</span>
        <div className="h-1.5 flex-1 rounded bg-muted"><div className="h-1.5 rounded bg-primary" style={{ width: `${pct}%` }} /></div>
        <Button variant="ghost" size="sm" onClick={() => { if (ref.current) { ref.current.currentTime = start; ref.current.play() } }}>
          <RotateCcw className="mr-1 h-3.5 w-3.5" /> Da capo
        </Button>
      </div>
    </div>
  )
}

function Lavagna({ m, idx, lectureId, audio, voce }: {
  m: GuidedMoment; idx: number; lectureId: number; audio: Record<string, string>; voce: ReturnType<typeof useVoce>
}) {
  const [shown, setShown] = useState(1)
  const [auto, setAuto] = useState(false)
  const url = (j: number) => mediaUrl(lectureId, audio[`m${idx}_lav${j}.mp3`])
  const reveal = (j: number, chain: boolean) => {
    setShown(Math.max(shown, j + 1))
    voce.play(url(j), chain && j + 1 < m.lavagna.length ? () => reveal(j + 1, true) : () => setAuto(false))
  }
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => { setAuto(true); setShown(1); reveal(0, true) }} disabled={auto}>
          <Play className="mr-1 h-4 w-4" /> Spiegamela alla lavagna
        </Button>
        {auto && <Button size="sm" variant="outline" onClick={() => { voce.stop(); setAuto(false) }}><Pause className="mr-1 h-4 w-4" /> Ferma</Button>}
      </div>
      <div className="rounded-xl border border-emerald-900/40 bg-[#0f1a14] p-5 shadow-inner">
        <ol className="space-y-4">
          {m.lavagna.slice(0, shown).map((s, j) => (
            <li key={j} className="animate-in fade-in slide-in-from-bottom-2 duration-500">
              <div className="flex items-start gap-3">
                <span className="mt-1 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-800/60 text-xs text-emerald-100">{j + 1}</span>
                <div className="flex-1">
                  <MathMarkdown content={s.scritto} className="text-[1.05rem] text-emerald-50" />
                  <p className="mt-1 text-sm italic text-emerald-200/70">{s.detto}</p>
                </div>
                <button className="text-emerald-300/70 hover:text-emerald-100" onClick={() => voce.play(url(j))} aria-label="Riascolta">
                  <Volume2 className="h-4 w-4" />
                </button>
              </div>
            </li>
          ))}
        </ol>
      </div>
      {shown < m.lavagna.length && !auto && (
        <Button variant="outline" onClick={() => reveal(shown, false)}>Passo successivo <ChevronRight className="ml-1 h-4 w-4" /></Button>
      )}
    </div>
  )
}

const WORK_VERDICTS: Record<GuidedCheckWorkResult["esito"], { label: string; variant: BadgeProps["variant"] }> = {
  corretto: { label: "Corretto", variant: "success" },
  parziale: { label: "Parziale", variant: "warning" },
  da_rivedere: { label: "Da rivedere", variant: "destructive" },
}

function Quaderno({ m, lectureId, momentIdx, courseId }: { m: GuidedMoment; lectureId: number; momentIdx: number; courseId?: number | null }) {
  const q = m.quaderno
  const queryClient = useQueryClient()
  const [left, setLeft] = useState<number | null>(null)
  const [hint, setHint] = useState(false)
  const [passi, setPassi] = useState(0)
  const [photos, setPhotos] = useState<string[]>([])
  const [uploadingPhotos, setUploadingPhotos] = useState(false)
  const [noteText, setNoteText] = useState("")
  const note = noteText.trim()
  const check = useMutation({
    mutationFn: () => api.checkGuidedQuaderno(lectureId, momentIdx, { images: photos, text: note || undefined }),
  })
  const feedback = check.data
  const verdict = feedback && WORK_VERDICTS[feedback.esito]
  const save = useMutation({
    mutationFn: (id: number) => {
      const sections = [`## Consegna\n\n${q.consegna}`]
      if (note) sections.push(`## Appunti o risposta finale\n\n${note}`)
      if (feedback && verdict) {
        sections.push(`## Feedback AI · ${verdict.label}\n\n${feedback.feedback_md}`)
        if (feedback.errore_principale) sections.push(`**Errore principale**\n\n${feedback.errore_principale}`)
        if (feedback.prossimo_passo) sections.push(`**Prossimo passo**\n\n${feedback.prossimo_passo}`)
        if (feedback.foto?.avviso) sections.push(feedback.foto.avviso)
      }
      return studyApi.createNote({
        course_id: id,
        lecture_id: lectureId,
        timestamp_s: m.inizio_s,
        body: sections.join("\n\n"),
        tags: ["esercizio", "guidata"],
      })
    },
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ["study-notes"] }) },
  })
  const { reset: resetCheck } = check
  const { reset: resetSave } = save
  const busy = check.isPending || save.isPending

  useEffect(() => {
    if (left === null || left <= 0) return
    const id = setTimeout(() => setLeft(left - 1), 1000)
    return () => clearTimeout(id)
  }, [left])
  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-amber-700/40 bg-amber-950/20 p-5">
        <p className="mb-2 flex items-center gap-2 text-sm font-medium text-amber-300"><NotebookPen className="h-4 w-4" /> Prendi il quaderno · circa {q.minuti} min</p>
        <MathMarkdown content={q.consegna} />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {left === null
          ? <Button onClick={() => setLeft(q.minuti * 60)}><Play className="mr-1 h-4 w-4" /> Avvia il timer</Button>
          : <span className={cn("rounded-md px-3 py-1.5 font-mono text-lg", left === 0 ? "bg-amber-600/30 text-amber-200" : "bg-muted")}>
              {left === 0 ? "Tempo!" : `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`}
            </span>}
        <Button variant="outline" onClick={() => setHint(true)} disabled={hint}><Lightbulb className="mr-1 h-4 w-4" /> Suggerimento</Button>
        <Button variant="outline" onClick={() => setPassi(Math.min(q.passi.length, passi + 1))} disabled={passi >= q.passi.length}>
          {passi === 0 ? "Mostra la soluzione passo passo" : "Passo successivo"}
        </Button>
      </div>
      {hint && <Card><CardContent className="pt-4"><MathMarkdown content={q.suggerimento} /></CardContent></Card>}
      {passi > 0 && (
        <ol className="space-y-3">
          {q.passi.slice(0, passi).map((p, i) => (
            <li key={i} className="flex gap-3"><span className="text-muted-foreground">{i + 1}.</span><MathMarkdown content={p} className="flex-1" /></li>
          ))}
          {passi >= q.passi.length && (
            <li className="rounded-md border border-emerald-700/40 bg-emerald-950/30 p-3"><span className="text-sm text-emerald-300">Risultato: </span><MathMarkdown content={q.risultato} /></li>
          )}
        </ol>
      )}
      <section className="space-y-3 rounded-xl border border-neutral-200 p-4 dark:border-neutral-700" aria-label="Verifica il tuo svolgimento">
        <h3 className="text-sm font-semibold">Verifica il tuo svolgimento (foto, PDF o telefono)</h3>
        <PhotoUpload
          photos={photos}
          onPhotosChange={(items) => { setPhotos(items); resetCheck(); resetSave() }}
          onBusyChange={setUploadingPhotos}
          maxPhotos={4}
          label="Foto o PDF dello svolgimento"
          disabled={busy}
        />
        <label className="block space-y-1 text-sm">
          <span>Appunti o risposta finale (facoltativo)</span>
          <textarea
            value={noteText}
            onChange={(event) => { setNoteText(event.target.value); resetCheck(); resetSave() }}
            disabled={busy}
            rows={3}
            className="block w-full rounded-md border border-neutral-200 bg-neutral-50 p-2 text-base focus-visible:outline-2 focus-visible:outline-accent-500 dark:border-neutral-700 dark:bg-neutral-950"
          />
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" disabled={busy || uploadingPhotos || (!photos.length && !note)} onClick={() => { resetSave(); check.mutate() }}>
            {check.isPending ? "Controllo in corso…" : "Fai controllare all'AI"}
          </Button>
          {courseId != null && (
            <Button type="button" variant="outline" disabled={busy || save.isSuccess} onClick={() => save.mutate(courseId)}>
              {save.isPending ? "Salvataggio in corso…" : "Salva esercizio nel Quaderno"}
            </Button>
          )}
          {save.isSuccess && <Link to="/quaderno" className="text-sm font-medium underline">Apri nel Quaderno</Link>}
        </div>
        {check.error && <p role="alert" className="text-sm text-error-600">{describeError(check.error, "Verifica dello svolgimento non riuscita.")}</p>}
        {save.error && <p role="alert" className="text-sm text-error-600">{describeError(save.error, "Salvataggio nel Quaderno non riuscito.")}</p>}
        {feedback && verdict && (
          <div className="space-y-2 rounded-lg border border-neutral-200 p-3 text-sm dark:border-neutral-700" aria-live="polite">
            <Badge variant={verdict.variant}>{verdict.label}</Badge>
            <MathMarkdown content={feedback.feedback_md} />
            {feedback.errore_principale && <div><p className="font-medium">Errore principale</p><MathMarkdown content={feedback.errore_principale} /></div>}
            {feedback.prossimo_passo && <div><p className="font-medium">Prossimo passo</p><MathMarkdown content={feedback.prossimo_passo} /></div>}
            {feedback.foto?.avviso && <p className="rounded-md bg-warning-500/10 p-2">{feedback.foto.avviso}</p>}
          </div>
        )}
      </section>
    </div>
  )
}

function Verifica({ m, onDone }: { m: GuidedMoment; onDone: (ok: number) => void }) {
  const [ans, setAns] = useState<Record<number, number>>({})
  const done = m.verifica.length > 0 && m.verifica.every((_, i) => ans[i] !== undefined)
  useEffect(() => {
    if (done) onDone(m.verifica.filter((q, i) => ans[i] === q.corretta).length)
  }, [done]) // eslint-disable-line react-hooks/exhaustive-deps
  if (!m.verifica.length) return <p className="text-sm text-muted-foreground">Nessuna domanda per questo momento.</p>
  return (
    <div className="space-y-5">
      {m.verifica.map((q, i) => (
        <div key={i} className="space-y-2">
          <MathMarkdown content={q.domanda} className="font-medium" />
          <div className="grid gap-2">
            {q.opzioni.map((o, j) => {
              const picked = ans[i] !== undefined
              const right = j === q.corretta
              return (
                <button key={j} disabled={picked} onClick={() => setAns({ ...ans, [i]: j })}
                  className={cn("rounded-lg border px-3 py-2 text-left text-sm transition",
                    !picked && "hover:border-primary hover:bg-primary/5",
                    picked && right && "border-emerald-600 bg-emerald-950/40",
                    picked && ans[i] === j && !right && "border-red-600 bg-red-950/40")}>
                  <span className="flex items-center gap-2">
                    {picked && right && <Check className="h-4 w-4 text-emerald-400" />}
                    {picked && ans[i] === j && !right && <X className="h-4 w-4 text-red-400" />}
                    <MathMarkdown content={o} />
                  </span>
                </button>
              )
            })}
          </div>
          {ans[i] !== undefined && <MathMarkdown content={`*${ans[i] === q.corretta ? "Giusto." : "Non proprio."}* ${q.perche}`} className="text-sm text-muted-foreground" />}
        </div>
      ))}
    </div>
  )
}

function Ascolto({ lectureId, audio, lesson }: { lectureId: number; audio: Record<string, string>; lesson: GuidedLesson }) {
  const src = mediaUrl(lectureId, audio["ascolto.mp3"])
  const [open, setOpen] = useState(false)
  return (
    <Card>
      <CardContent className="space-y-3 pt-5">
        <p className="flex items-center gap-2 font-medium"><Headphones className="h-4 w-4" /> Modalità ascolto · circa 10 min</p>
        <p className="text-sm text-muted-foreground">Per il treno, la palestra o prima di dormire: la lezione raccontata, senza schermo.</p>
        {src ? <audio controls preload="none" src={src} className="w-full" /> : <p className="text-sm text-muted-foreground">Audio in preparazione.</p>}
        <button className="text-sm text-primary" onClick={() => setOpen(!open)}>{open ? "Nascondi il testo" : "Leggi il testo"}</button>
        {open && <p className="whitespace-pre-line text-sm leading-relaxed text-muted-foreground">{lesson.ascolto}</p>}
      </CardContent>
    </Card>
  )
}

export function Guidata() {
  const { lectureId: raw } = useParams()
  const lectureId = Number(raw)
  const qc = useQueryClient()
  const voce = useVoce()
  const guided = useQuery({
    queryKey: ["guided", lectureId],
    queryFn: () => api.getGuidedLesson(lectureId),
    refetchInterval: (q) => (q.state.data && ["in_coda", "in_preparazione"].includes(q.state.data.status) ? 5000 : false),
  })
  const lecture = useQuery({ queryKey: ["lecture", lectureId], queryFn: () => api.getLecture(lectureId) })
  const prepare = useMutation({
    mutationFn: () => api.prepareGuidedLesson(lectureId),
    onSuccess: (d) => qc.setQueryData(["guided", lectureId], d),
  })
  const complete = useMutation({
    mutationFn: (minutes?: number) => studyApi.markDone(`guidata:${lectureId}`, minutes),
    onSuccess: () => Promise.all([
      qc.invalidateQueries({ queryKey: scheduledPlanKey }),
      qc.invalidateQueries({ queryKey: ["study-topic-coverage"] }),
    ]),
  })
  const media = useMemo(() => (lecture.data ? toLectureMedia(lecture.data, lectureId) : null), [lecture.data, lectureId])
  const [mi, setMi] = useState(-1)  // -1 = introduzione, n = fine
  const [fase, setFase] = useState<Fase>("prof")
  const [score, setScore] = useState<Record<number, number>>({})

  const data = guided.data
  const lesson = data?.lesson
  const audio = data?.audio ?? {}
  const courseId = media?.courseId

  if (guided.isLoading) return <div className="flex justify-center p-12"><Loader2 className="h-6 w-6 animate-spin" /></div>
  if (guided.error) return <p className="p-6 text-red-400">{describeError(guided.error)}</p>

  const header = (
    <div className="mb-6 flex items-start gap-3">
      <Link to={courseId ? `/corsi/${courseId}?tab=lezioni` : "/corsi"} className="mt-1 text-muted-foreground hover:text-foreground"><ArrowLeft className="h-5 w-5" /></Link>
      <div className="flex-1">
        <p className="text-xs uppercase tracking-wide text-muted-foreground">Lezione guidata · {media?.title ?? ""}</p>
        <h1 className="text-2xl font-semibold">{lesson?.titolo ?? media?.title ?? "Lezione"}</h1>
      </div>
    </div>
  )

  if (!lesson) {
    const busy = data?.status === "in_coda" || data?.status === "in_preparazione" || prepare.isPending
    return (
      <div className="mx-auto max-w-3xl p-6">
        {header}
        <Card><CardContent className="space-y-4 pt-6">
          <p>Questa lezione non ha ancora la versione guidata: i momenti chiave con il prof, la spiegazione semplice a voce, la lavagna e l'esercizio sul quaderno.</p>
          {data?.status?.startsWith("errore") && <p className="text-sm text-red-400">{data.status}</p>}
          {prepare.error && <p className="text-sm text-red-400">{describeError(prepare.error)}</p>}
          <Button onClick={() => prepare.mutate()} disabled={busy}>
            {busy ? <><Loader2 className="mr-2 h-4 w-4 animate-spin" /> In preparazione (qualche minuto)…</> : <><Sparkles className="mr-2 h-4 w-4" /> Prepara la lezione guidata</>}
          </Button>
        </CardContent></Card>
      </div>
    )
  }

  const N = lesson.momenti.length
  const m = mi >= 0 && mi < N ? lesson.momenti[mi] : null
  const minuti = data?.estimated_minutes
  const go = (i: number) => { voce.stop(); setMi(i); setFase("prof"); window.scrollTo({ top: 0 }) }
  const faseIdx = FASI.findIndex((f) => f.id === fase)
  const nextFase = () => {
    voce.stop()
    if (faseIdx < FASI.length - 1) setFase(FASI[faseIdx + 1].id)
    else {
      if (mi + 1 === N && !complete.isSuccess && !complete.isPending) complete.mutate(minuti)
      go(mi + 1)
    }
  }

  return (
    <div className="mx-auto max-w-4xl p-4 md:p-6">
      {header}

      {/* avanzamento */}
      <div className="mb-6 flex items-center gap-1.5">
        <button onClick={() => go(-1)} className={cn("h-2 w-6 rounded-full", mi === -1 ? "bg-primary" : "bg-primary/40")} aria-label="Introduzione" />
        {lesson.momenti.map((x, i) => (
          <button key={i} onClick={() => go(i)} title={x.titolo}
            className={cn("h-2 flex-1 rounded-full", i === mi ? "bg-primary" : i < mi || mi === N ? "bg-primary/40" : "bg-muted")} />
        ))}
        <button onClick={() => go(N)} className={cn("h-2 w-6 rounded-full", mi === N ? "bg-primary" : "bg-muted")} aria-label="Fine" />
      </div>

      {mi === -1 && (
        <div className="space-y-5">
          <Card><CardContent className="space-y-4 pt-6">
            <p className="text-lg leading-relaxed">{lesson.perche_conta}</p>
            <div className="flex flex-wrap gap-2">
              <VoiceButton url={mediaUrl(lectureId, audio["intro.mp3"])} voce={voce} label="Ascolta l'introduzione" />
            </div>
            <p className="text-sm text-muted-foreground">{N} momenti chiave{minuti !== undefined && <> · circa {minuti} minuti invece di {Math.round((lecture.data?.duration ?? 0) / 60) || "—"} di registrazione</>}</p>
            {lesson.prima_di_iniziare.length > 0 && (
              <div>
                <p className="mb-2 text-sm font-medium">Prima di iniziare, rinfresca:</p>
                <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">{lesson.prima_di_iniziare.map((p, i) => <li key={i}><MathMarkdown content={p} /></li>)}</ul>
              </div>
            )}
            <ol className="space-y-1 text-sm">
              {lesson.momenti.map((x, i) => (
                <li key={i}><button onClick={() => go(i)} className="text-left hover:text-primary">{i + 1}. {x.titolo} <span className="text-muted-foreground">· {x.idea}</span></button></li>
              ))}
            </ol>
            <Button size="lg" onClick={() => go(0)}><Play className="mr-2 h-4 w-4" /> Inizia</Button>
          </CardContent></Card>
          <Ascolto lectureId={lectureId} audio={audio} lesson={lesson} />
        </div>
      )}

      {m && (
        <div className="space-y-5">
          <div>
            <p className="text-sm text-muted-foreground">Momento {mi + 1} di {N}</p>
            <h2 className="text-xl font-semibold">{m.titolo}</h2>
            <p className="mt-1 text-primary">{m.idea}</p>
          </div>
          <div className="flex flex-wrap gap-1 rounded-lg bg-muted/40 p-1">
            {FASI.map((f) => (
              <button key={f.id} onClick={() => { voce.stop(); setFase(f.id) }}
                className={cn("flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm", fase === f.id ? "bg-background shadow" : "text-muted-foreground hover:text-foreground")}>
                <f.icon className="h-4 w-4" /> {f.label}
              </button>
            ))}
          </div>

          <Card><CardContent className="pt-6">
            {fase === "prof" && (
              <div className="space-y-3">
                <p className="text-sm text-muted-foreground">Guarda il prof che spiega proprio questo punto ({Math.round((m.fine_s - m.inizio_s) / 60)} min). Il video si ferma da solo.</p>
                <Spezzone src={media?.videoUrl ?? media?.audioUrl ?? null} start={m.inizio_s} end={m.fine_s} />
              </div>
            )}
            {fase === "semplice" && (
              <div className="space-y-4">
                <VoiceButton url={mediaUrl(lectureId, audio[`m${mi}_semplice.mp3`])} voce={voce} label="Ascolta la spiegazione" />
                <p className="text-[1.05rem] leading-relaxed">{m.semplice}</p>
                <p className="flex gap-2 rounded-md bg-muted/40 p-3 text-sm text-muted-foreground"><BookOpen className="mt-0.5 h-4 w-4 shrink-0" />{m.contesto}</p>
              </div>
            )}
            {fase === "lavagna" && <Lavagna key={JSON.stringify([lectureId, mi, m.lavagna])} m={m} idx={mi} lectureId={lectureId} audio={audio} voce={voce} />}
            {fase === "quaderno" && <Quaderno key={JSON.stringify([lectureId, mi, m])} m={m} lectureId={lectureId} momentIdx={mi} courseId={courseId} />}
            {fase === "verifica" && <Verifica key={JSON.stringify([lectureId, mi, m.verifica])} m={m} onDone={(ok) => setScore((s) => ({ ...s, [mi]: ok }))} />}
          </CardContent></Card>

          <div className="flex justify-between">
            <Button variant="ghost" onClick={() => (faseIdx > 0 ? setFase(FASI[faseIdx - 1].id) : go(mi - 1))}><ArrowLeft className="mr-1 h-4 w-4" /> Indietro</Button>
            <Button onClick={nextFase}>{faseIdx < FASI.length - 1 ? <>Avanti: {FASI[faseIdx + 1].label}</> : mi + 1 < N ? "Prossimo momento" : "Concludi"} <ArrowRight className="ml-1 h-4 w-4" /></Button>
          </div>
        </div>
      )}

      {mi === N && (
        <div className="space-y-5">
          <Card><CardContent className="space-y-4 pt-6">
            <h2 className="text-xl font-semibold">Cosa porti a casa</h2>
            <ul className="space-y-2">{lesson.porta_a_casa.map((p, i) => <li key={i} className="flex gap-2"><Check className="mt-1 h-4 w-4 shrink-0 text-emerald-400" /><MathMarkdown content={p} /></li>)}</ul>
            {Object.keys(score).length > 0 && (
              <p className="text-sm text-muted-foreground">Verifiche: {Object.values(score).reduce((a, b) => a + b, 0)} risposte giuste su {lesson.momenti.reduce((s, x) => s + x.verifica.length, 0)}.</p>
            )}
          </CardContent></Card>
          {lesson.segnali_esame.length > 0 && (
            <Card><CardContent className="space-y-2 pt-6">
              <h3 className="font-medium">⚠ Cosa ha detto il prof sull'esame</h3>
              {lesson.segnali_esame.map((s, i) => <p key={i} className="text-sm">«{s.citazione}» <span className="text-muted-foreground">▶ {formatTime(s.inizio_s)}</span></p>)}
            </CardContent></Card>
          )}
          <Ascolto lectureId={lectureId} audio={audio} lesson={lesson} />
          {complete.error && <p role="alert" className="text-sm text-red-400">{describeError(complete.error)}</p>}
          <div className="flex flex-wrap gap-2">
            {!complete.isSuccess && <Button disabled={complete.isPending} onClick={() => complete.mutate(minuti)}>
              {complete.isPending ? "Salvataggio…" : "Segna come fatta"}
            </Button>}
            <Button variant="outline" onClick={() => go(0)}><RotateCcw className="mr-1 h-4 w-4" /> Rifai dall'inizio</Button>
            {courseId && <Link to={`/corsi/${courseId}?tab=lezioni`}><Button>Torna al corso</Button></Link>}
          </div>
        </div>
      )}
    </div>
  )
}
