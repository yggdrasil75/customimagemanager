# esrgan changelog

## 1.0.1

- The Upscale buttons (AI tools, gallery bulk bar) need write on `ai.upscale`: a read-only user no longer sees buttons that answer 403.

## 1.1.0

- Upscale and Upscale selected are declared buttons; the desktop app gets a declared Upscale dialog (factor, output, recent jobs with Cancel).
- Settings -> Upscale's recent jobs are a declared panel; upscale.js no longer draws buttons or the settings box.

## 1.2.0

- Upscale is an action (group Image tools, starred by default) that opens the Upscale dialog for the file or the selection (desktop: the declared dialog); the Upscale / Upscale selected buttons are gone.

## 1.2.1

- A replaced original is kept through the encoding module, so it shows under the file's Original button.

## 1.2.2

- The desktop panel no longer says it is desktop-only; being named with `desktop=` says so.

## 1.2.3

- Upscales are the job `upscale` (live, priority 3) in Settings -> Stats & jobs.
- Its queue is one of the thread manager's.

## 1.2.4

- Kept originals are listed as such in Settings -> Storage.