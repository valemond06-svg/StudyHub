/**
 * Ridimensiona l'immagine mantenendo il rapporto d'aspetto (massimo maxDim px sul lato lungo)
 * ed esporta come data URL JPEG compresso con qualità quality.
 */
export async function compressImage(
  file: File,
  maxDim: number = 1600,
  quality: number = 0.82
): Promise<string> {
  return new Promise((resolve, reject) => {
    if (!file.type.startsWith("image/")) {
      reject(new Error("Il file selezionato non è un'immagine valida."))
      return
    }

    const reader = new FileReader()
    reader.onerror = () => reject(new Error("Errore nella lettura del file immagine."))
    reader.onload = () => {
      const dataUrl = reader.result as string

      // Fallback per ambienti non-browser o privi di supporto canvas completo
      if (typeof window === "undefined" || typeof document === "undefined") {
        resolve(dataUrl)
        return
      }

      const img = new Image()
      img.onerror = () => {
        // Se non caricabile via Image (es. mock o svg), usa il dataUrl originale
        resolve(dataUrl)
      }
      img.onload = () => {
        try {
          let { width, height } = img

          if (!width || !height) {
            resolve(dataUrl)
            return
          }

          if (width > maxDim || height > maxDim) {
            if (width > height) {
              height = Math.round((height * maxDim) / width)
              width = maxDim
            } else {
              width = Math.round((width * maxDim) / height)
              height = maxDim
            }
          }

          const canvas = document.createElement("canvas")
          canvas.width = width
          canvas.height = height
          const ctx = canvas.getContext("2d")

          if (!ctx) {
            resolve(dataUrl)
            return
          }

          ctx.imageSmoothingEnabled = true
          ctx.imageSmoothingQuality = "high"
          ctx.drawImage(img, 0, 0, width, height)

          const compressed = canvas.toDataURL("image/jpeg", quality)
          resolve(compressed)
        } catch (err) {
          console.warn("Compressione canvas fallita, fallback:", err)
          resolve(dataUrl)
        }
      }
      img.src = dataUrl
    }
    reader.readAsDataURL(file)
  })
}
