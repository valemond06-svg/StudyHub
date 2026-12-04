import { useState } from "react"
import { Link, useParams, useSearchParams } from "react-router-dom"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { PhotoUpload } from "@/components/camera/PhotoUpload"
import { StudyError, studyMuted } from "@/components/study/StudyFields"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { MathInline, MathMarkdown } from "@/components/ui/math-markdown"
import { Progress } from "@/components/ui/progress"
import { studyApi, workloadKey, type DiagnosticAnswer, type DiagnosticRun, type DiagnosticStatus } from "@/lib/api-study"
import { scheduledPlanKey } from "@/lib/study-navigation"

const labels: Record<DiagnosticStatus, string> = {
  padroneggiato: "Padroneggiato",
  ripassare: "Da ripassare",
  studiare: "Da studiare",
  non_misurato: "Non misurato",
}

function Question({
  run, question, onAnswer, busy,
}: {
  run: DiagnosticRun
  question: NonNullable<DiagnosticRun["question"]>
  onAnswer: (answer: DiagnosticAnswer) => void
  busy: boolean
}) {
  const [choice, setChoice] = useState<number>()
  const [confidence, setConfidence] = useState<number>()
  const [text, setText] = useState("")
  const [photos, setPhotos] = useState<string[]>([])
  const [uploading, setUploading] = useState(false)
  const exercise = question.kind === "esercizio"
  const base = { item_id: question.id, position: run.position, confidence }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{exercise ? "Esercizio facoltativo" : `Domanda ${run.closed_answered + 1} di massimo ${run.max_questions}`}</CardTitle>
      </CardHeader>
      <CardContent>
        <form className="space-y-4" onSubmit={(event) => {
          event.preventDefault()
          onAnswer(exercise ? { ...base, text, images: photos } : { ...base, choice })
        }}>
          <MathMarkdown content={question.prompt_md} />
          {exercise ? (
            <div className="space-y-3">
              <p className={studyMuted}>La correzione dello svolgimento usa l’AI secondo le impostazioni di privacy di StudyHub.</p>
              <label className="block space-y-1">
                <span>Svolgimento</span>
                <textarea className="block min-h-28 w-full rounded-md border bg-transparent p-2" value={text}
                  disabled={busy} onChange={(event) => setText(event.currentTarget.value)} />
              </label>
              <PhotoUpload photos={photos} onPhotosChange={setPhotos} disabled={busy} onBusyChange={setUploading} />
            </div>
          ) : (
            <>
              <fieldset disabled={busy} className="space-y-2">
                <legend className="sr-only">Scegli una risposta</legend>
                {question.options?.map((option, index) => (
                  <label key={index} className="flex items-start gap-3 rounded-md border px-3 py-2">
                    <input type="radio" name="choice" value={index} checked={choice === index} className="mt-1"
                      onChange={() => setChoice(index)} />
                    <MathInline content={option} />
                  </label>
                ))}
              </fieldset>
              <label className="flex flex-wrap items-center gap-2 text-sm">
                Fiducia
                <select className="rounded-md border bg-transparent p-1.5" value={confidence ?? ""}
                  disabled={busy} onChange={(event) => setConfidence(Number(event.currentTarget.value) || undefined)}>
                  <option value="">Facoltativa</option>
                  <option value="1">1 · Poco sicuro</option>
                  <option value="2">2 · Abbastanza sicuro</option>
                  <option value="3">3 · Sicuro</option>
                </select>
              </label>
            </>
          )}
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy || (exercise ? uploading || (!text.trim() && !photos.length) : choice === undefined)}>
              {exercise ? "Correggi svolgimento" : "Conferma risposta"}
            </Button>
            {!exercise && <Button type="button" variant="outline" disabled={busy}
              onClick={() => onAnswer({ ...base, unknown: true })}>Non lo so</Button>}
          </div>
        </form>
      </CardContent>
    </Card>
  )
}

function Result({ run }: { run: DiagnosticRun & { result: NonNullable<DiagnosticRun["result"]> } }) {
  const { result } = run
  return (
    <>
      <Card>
        <CardHeader><CardTitle>Prontezza del corso · {result.percent}%</CardTitle></CardHeader>
        <CardContent className="space-y-2">
          <Progress value={result.percent} aria-label="Prontezza del corso" />
          <p className={studyMuted}>Intervallo stimato al 90% · {result.low}–{result.high}%</p>
          <p className={studyMuted}>{result.measured} argomenti misurati su {result.total}.</p>
        </CardContent>
      </Card>
      <div className="space-y-3">
        {result.chapters.map((chapter) => (
          <Card key={chapter.name}>
            <CardHeader><CardTitle>{chapter.name}</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <Progress value={chapter.percent} aria-label={`Prontezza per ${chapter.name}`} />
              <p className={studyMuted}>{chapter.percent}% · intervallo {chapter.low}–{chapter.high}%</p>
              <ul className="divide-y">
                {chapter.topics.map((topic) => (
                  <li key={topic.id} className="flex flex-wrap items-baseline justify-between gap-2 py-2.5">
                    <div>
                      <p className="font-medium">{topic.name}</p>
                      <p className={studyMuted}>{labels[topic.status]}{topic.status !== "non_misurato" && ` · ${topic.percent}%`}</p>
                    </div>
                    {(topic.status === "studiare" || topic.status === "ripassare") && (
                      <div className="flex gap-3 text-sm underline underline-offset-2">
                        <Link to={`/impara/${topic.id}`}>Impara</Link>
                        <Link to={`/studio/${run.course_id}?topic=${topic.id}`}>Studio</Link>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </CardContent>
          </Card>
        ))}
        {result.exercises.length > 0 && (
          <Card>
            <CardHeader><CardTitle>Correzione degli esercizi</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              {result.exercises.map((exercise, index) => (
                <div key={index}>
                  <p className="font-medium">Esercizio {index + 1} · {Math.round(exercise.score * 100)}%</p>
                  {exercise.feedback_md && <MathMarkdown content={exercise.feedback_md} />}
                </div>
              ))}
            </CardContent>
          </Card>
        )}
      </div>
    </>
  )
}

export function Diagnostico() {
  const { courseId } = useParams()
  const [params, setParams] = useSearchParams()
  const client = useQueryClient()
  const id = Number(courseId)
  const runId = Number(params.get("run"))
  const key = ["diagnostic-run", runId]
  const runQuery = useQuery({ queryKey: key, queryFn: () => studyApi.diagnosticNext(runId), enabled: runId > 0 })
  const start = useMutation({
    mutationFn: (restart: boolean) => studyApi.startDiagnostic(id, restart),
    onSuccess: (run) => {
      client.setQueryData(["diagnostic-run", run.id], run)
      setParams({ run: String(run.id) }, { replace: true })
    },
  })
  const answer = useMutation({
    mutationFn: (body: DiagnosticAnswer) => studyApi.answerDiagnostic(runId, body),
    onSuccess: () => client.invalidateQueries({ queryKey: key }),
  })
  const finish = useMutation({
    mutationFn: (apply: boolean) => studyApi.finishDiagnostic(runId, apply),
    onSuccess: async (run) => {
      client.setQueryData(key, run)
      await Promise.all([
        client.invalidateQueries({ queryKey: workloadKey }),
        client.invalidateQueries({ queryKey: scheduledPlanKey }),
        client.invalidateQueries({ queryKey: ["study-topic-coverage", run.course_id] }),
      ])
    },
  })
  const run = runQuery.data
  const busy = answer.isPending || finish.isPending || start.isPending
  const error = start.error || runQuery.error || answer.error || finish.error

  return (
    <section className="mx-auto max-w-3xl space-y-5">
      <header className="space-y-1">
        <Link to="/piano" className="text-sm underline underline-offset-2">Torna al Piano</Link>
        <h1 className="text-2xl font-semibold">Test di livello</h1>
        {run && <p className={studyMuted}>{run.course_name}</p>}
      </header>
      <StudyError error={error} />
      {runId > 0 && error && (
        <Button type="button" variant="outline" disabled={busy} onClick={() => {
          answer.reset()
          finish.reset()
          start.reset()
          void runQuery.refetch()
        }}>Ricarica il test</Button>
      )}
      {!runId && (
        <div className="space-y-3">
          <p className={studyMuted}>Fino a 30 domande. Puoi tornare al Piano e riprendere in seguito.</p>
          <Button type="button" disabled={busy || !Number.isSafeInteger(id) || id < 1}
            onClick={() => start.mutate(false)}>Inizia o riprendi</Button>
        </div>
      )}
      {runId > 0 && runQuery.isPending && <p role="status">Caricamento del test…</p>}
      {run?.question && (
        <Question key={`${run.id}-${run.position}-${run.question.id}`} run={run} question={run.question}
          busy={busy} onAnswer={(body) => answer.mutate(body)} />
      )}
      {run?.can_finish && (
        <Button type="button" disabled={busy} onClick={() => finish.mutate(false)}>Vedi il risultato</Button>
      )}
      {run?.result && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            {run.preparation_applied ? <p role="status">Preparazione aggiornata nel Piano.</p> : (
              <Button type="button" disabled={busy} onClick={() => finish.mutate(true)}>
                Imposta «Già preparato» al {run.result.percent}%
              </Button>
            )}
            <Button type="button" variant="outline" disabled={busy} onClick={() => start.mutate(true)}>Nuovo test</Button>
          </div>
          <Result run={{ ...run, result: run.result }} />
        </>
      )}
    </section>
  )
}
