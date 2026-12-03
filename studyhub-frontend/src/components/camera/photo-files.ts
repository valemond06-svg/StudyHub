export function isPdf(file: File) {
  return file.type === "application/pdf" || /\.pdf$/i.test(file.name)
}

export function getPhotoUploadFiles(files: FileList | File[] | null | undefined) {
  return Array.from(files ?? []).filter((file) => isPdf(file) || file.type.startsWith("image/"))
}

export function readPdf(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error("Impossibile leggere il file PDF."))
    reader.onload = () => resolve(reader.result as string)
    reader.readAsDataURL(file.type === "application/pdf" ? file : new Blob([file], { type: "application/pdf" }))
  })
}
