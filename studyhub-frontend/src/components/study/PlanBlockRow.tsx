import { Link } from "react-router-dom"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Timer } from "lucide-react"
import { Button } from "@/components/ui/button"
import { MathInline } from "@/components/ui/math-markdown"
import { StudyError } from "@/components/study/StudyFields"
import { scheduledPlanKey, useFocusDraft } from "@/lib/study-navigation"
import { studyApi, workloadKey, type ScheduledBlock } from "@/lib/api-study"

export function PlanBlockRow({ block }: { block: ScheduledBlock }) {
  const client = useQueryClient()
  const openFocus = useFocusDraft((state) => state.openFocus)
  const done = useMutation({
    mutationFn: () => block.done ? studyApi.undoDone(block.item_id) : studyApi.markDone(block.item_id, block.minutes),
    onSuccess: () => Promise.all([
      client.invalidateQueries({ queryKey: scheduledPlanKey }),
      client.invalidateQueries({ queryKey: workloadKey }),
      client.invalidateQueries({ queryKey: ["study-topic-coverage"] }),
    ]),
  })
  const url = /^\/(?![/\\])/.test(block.link) ? new URL(block.link, window.location.origin) : null
  if (url?.pathname.startsWith("/studio/")) url.searchParams.set("block_id", block.item_id)
  const courseId = block.course_id
  return (
    <li className="space-y-2 border-b border-neutral-200 p-2 last:border-0 dark:border-neutral-800">
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1 break-words">
          <p className="text-sm font-medium"><MathInline content={block.title} /></p>
          <p className="text-xs text-neutral-500 dark:text-neutral-400">
            {block.start && block.end && <span className="tabular-nums">{block.start.slice(0, 5)}–{block.end.slice(0, 5)} · </span>}
            {block.course} · {block.minutes} min{block.done && " · Fatto"}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {!block.done && url && <Button asChild size="sm" variant="outline"><Link
            to={url.pathname + url.search + url.hash} aria-label={`Inizia ${block.title}`}>Inizia</Link></Button>}
          {!block.done && courseId && <Button variant="ghost" size="icon" aria-label={`Avvia focus per ${block.title}`} onClick={() => openFocus({
            courseId, task: block.title, minutes: block.minutes, blockId: block.item_id,
          })}><Timer className="size-4" /></Button>}
          <Button size="sm" variant="ghost" disabled={done.isPending} onClick={() => done.mutate()}>
            {block.done ? "Annulla" : "Fatto"}
          </Button>
        </div>
      </div>
      <StudyError error={done.error} />
    </li>
  )
}
