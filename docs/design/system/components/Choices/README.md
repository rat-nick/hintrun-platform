# Choices

Checkbox lists (classes to enroll in), the segmented visible/hidden radio, and the native file input.

- `hr-checks` (fieldset) › legend `hr-field__label` › `hr-checks__list` › `hr-check` labels with a native checkbox, the class name and a meta line (teacher, student count). Admins see every class, so the meta line must name the teacher.
- `hr-choice` (fieldset) › `hr-choice__options` › labels with native radios. The radio dot stays visible, so the state never depends on the cobalt fill. Used for „Ko vidi ovaj test?”.
- `hr-file`: the native `<input type="file">`, styled. Give `accept` (`.py,.txt` on S-5, `.csv,text/csv` on T-6) and say the limits in the help text, before the student picks a file.

**Don't** build custom checkboxes or a JavaScript dropzone: the native controls work with JavaScript off and with every screen reader.
