// PhotoUpload.tsx — badge-photo upload modal (spec 210 C11).
//
// Flow (design note, binding): file input → client 2 MiB / JPEG-PNG precheck
// (mirrors src/lib/photo_store's server-side limits) → base64 via FileReader
// → POST /{person_id}/photo (TrainingAcademy learner-photo shape, lld.md §2) →
// onClose(true) → PersonProfile refetches the composite and the badge photo
// re-renders. Server re-validates size + magic bytes; the precheck only
// spares the user a doomed upload.
import { useState } from 'react'

import { uploadPhoto } from '../../api/phonebook'
import type { PersonComposite, PhotoUploadRequest } from '../../api/phonebook'
import { PbModal } from './EditMode'
import { dataUrlToBase64, formatMiB, photoFileError } from './editHelpers'

interface PickedPhoto {
  dataUrl: string
  contentType: PhotoUploadRequest['content_type']
  sizeBytes: number
}

export function PhotoUploadModal({
  person,
  onClose,
}: {
  person: PersonComposite
  onClose: (changed: boolean) => void
}): JSX.Element {
  const [picked, setPicked] = useState<PickedPhoto | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [uploading, setUploading] = useState(false)

  const onPick = (file: File | null) => {
    setPicked(null)
    setErr(null)
    if (!file) return
    const problem = photoFileError(file)
    if (problem) {
      setErr(problem)
      return
    }
    const reader = new FileReader()
    reader.onload = () => {
      const dataUrl = typeof reader.result === 'string' ? reader.result : ''
      if (!dataUrlToBase64(dataUrl)) {
        setErr('Could not read that file. Pick the photo again.')
        return
      }
      setPicked({
        dataUrl,
        contentType: file.type === 'image/png' ? 'image/png' : 'image/jpeg',
        sizeBytes: file.size,
      })
    }
    reader.onerror = () => setErr('Could not read that file. Pick the photo again.')
    reader.readAsDataURL(file)
  }

  const onUpload = () => {
    if (!picked || uploading) return
    const photoData = dataUrlToBase64(picked.dataUrl)
    if (!photoData) {
      setErr('Could not read that file. Pick the photo again.')
      return
    }
    setUploading(true)
    setErr(null)
    uploadPhoto(person.person_id, { photo_data: photoData, content_type: picked.contentType })
      .then(() => onClose(true))
      .catch((e) => {
        setUploading(false)
        setErr(e instanceof Error ? e.message : String(e))
      })
  }

  return (
    <PbModal title="Change photo" onClose={() => onClose(false)}>
      <div className="m-body">
        <p className="pb-empty">
          JPEG or PNG, up to 2 MiB. It replaces the photo on {person.full_name}&rsquo;s badge for
          everyone in the Phone Book.
        </p>
        <input
          type="file"
          accept="image/jpeg,image/png"
          aria-label="Choose a photo"
          onChange={(event) => onPick(event.target.files?.[0] ?? null)}
        />
        {picked && (
          <>
            <div className="photo-preview">
              <img src={picked.dataUrl} alt="New badge photo preview" />
            </div>
            <span className="hint">{formatMiB(picked.sizeBytes)}</span>
          </>
        )}
        {err && <p className="pb-err" role="alert">{err}</p>}
      </div>
      <div className="m-foot">
        <button type="button" className="ghost" onClick={() => onClose(false)}>Cancel</button>
        <button type="button" className="btn-save" onClick={onUpload} disabled={!picked || uploading}>
          {uploading ? 'Uploading…' : 'Upload photo'}
        </button>
      </div>
    </PbModal>
  )
}
