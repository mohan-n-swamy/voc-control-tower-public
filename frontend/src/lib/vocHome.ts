/**
 * The VoC Control Tower's front door — one constant, one place.
 *
 * Every sub-app (FieldSpecialist 360 v2, TrainingAcademy) needs a way back out. Before this,
 * TrainingAcademy's "Back to VOC" pointed at `#pipeline` (the case pipeline, an
 * agent-only screen) while the tower's actual landing was Golden Flow, so the
 * escape hatch dropped viewers somewhere they may not even be allowed to see.
 *
 * App.tsx's landing fallbacks read from here too, so the tower's front door and
 * every "back" link cannot drift apart. Changing the landing means changing
 * this line — and `tests/test_voc_landing_contract.py` pins it.
 */
export const VOC_HOME_SCREEN = 'gf'
export const VOC_HOME_HASH = '#golden-flow'
export const VOC_HOME_LABEL = 'VoC Control Tower'
