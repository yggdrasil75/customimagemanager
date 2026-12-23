What is this?
An overly customizable media manager.  
The primary goal of this is customization and persistence of whatever you do.  
This operates as a media manager via a server process (either the portable and you run when you want it, or the installer) which presents a web portal on localhost:8000.  
You can then use the bulk uploader as a standalone utility to send your files to it.

The server is meant for managing your photos, or organizing your other media (books, movies, tv shows, and music)

All metadata of any kind (faces, lyrics, subtitles, etc) should be persistent.

You just download the installer, run it, wait for the first launch, and then open http://localhost:8000 in your browser, and you are good to go.
Upon first launch, you can go to settings, browse the modules, disable what you dont want, enable the ones you do, configure everything, restart the server, and use it.
Once everything is working right, go to devices tab, add your phone by scanning the QR (well, download the apk first. use that to scan). Then you can configure your settings on your app for what should auto upload and move on.  
You can set icloud to auto sync (but I dont have a mac, so I cant publish an iphone app), but google api is annoying, so that doesnt auto sync. or you can download your takeout and upload it with the bulk upload script.  
This does include your ebooks assuming google hasnt encrypted them too much.

There is a bunch of minor AI features, including running Koboldcpp via this, which enables you to use an LLM to help index your photos. It also has some more basic options, such as the common face clustering, pose detect, and semantic embedding (search images by content - theoretically works. but even google photos its kinda iffy).


install:

```
git clone https://github.com/yggdrasil75/customimagemanager
cd customimagemanager
./install.sh
./run.sh
```

`install.sh` installs the system packages, builds the venv, installs the
python deps and fetches the vendored front-end JS. Modes are the docker ones:

```
./install.sh                 # detect GPU (cuda/rocm/cpu), full deps
./install.sh cuda            # force a backend: cpu | cuda | rocm
./install.sh cpu --minimal   # backend wheels only, less of the optional modules
./update.sh                  # git pull + reinstall that mode's deps
./run.sh                     # runs the program, including some extra startup tasks.
```

Modules are enabled and disabled in Settings -> Modules, and enabling one installs its declared pip deps for you.


Desktop app (recommended not to be used yet. Please use your browser at localhost:8000):

```
./run_desktop.sh
```

alternatively:

```
docker compose up --build
```

with future runs just needing (outside of major updates):

```
docker compose up
```

or a prebuilt image (each release publishes one per backend):

```
docker run -p 8000:8000 -v ./data:/app/data -v ./media:/app/media ghcr.io/yggdrasil75/customimagemanager:latest       # cpu
docker run -p 8000:8000 -v ./data:/app/data -v ./media:/app/media ghcr.io/yggdrasil75/customimagemanager:ultralight   # viewer only
docker run --gpus all -p 8000:8000 -v ./data:/app/data -v ./media:/app/media ghcr.io/yggdrasil75/customimagemanager:cuda
docker run --device /dev/kfd --device /dev/dri -p 8000:8000 -v ./data:/app/data -v ./media:/app/media ghcr.io/yggdrasil75/customimagemanager:rocm
```

## HTTPS and secrets:

Settings > Connection security > HTTPS port makes the app answer HTTPS by itself (docker: publish that port too, `-p 8443:8443`).
Give it your certificate files, or leave them empty: the server signs its own, and each device installs the authority's certificate (a download on the same page) once.

Passwords and API keys are stored encrypted. The key is `secret.key`, next to app_config.json (docker: in data/): back it up together with them and media/, without it you have to enter them again (and pair your phones again).

## For windows users:

```
.\install.bat               # Install the program, attempts to detect the gpu.
.\update.bat                # updates the program and its modules.
.\run.bat                   # runs the program.
```

# Install version:

assuming github worked properly, releases should have an msi to install it as a service (always running).


## extended description:

no image manager met my needs while being compatible with linux, no monthly fee, and fast.

so, make my own.

Major features:
All metadata that this projects creates is stored in the metadata sidecar (.xmp).
This includes faces, tags, descriptions, ratings, favorites, etc.
This does not include program specific data (embeddings).
This project reads most metadata formats, and more importantly: it shows the user the metadata.
most non-generated fields are editable (ie: you cant edit size or thumbnail, but you can edit EXIF:PageName)
(if you find something that isnt written to a file, and you think it should be, then please tell me)

You can load various different YOLO models, and run them on your entire library, or a single image.
You can generate boxes for your dog, your cat, your car, whatever else you might want using that.
This includes segmentation models, as well as SAM 2, SAM 3, FastSAM, MobileSam, and so on, allowing segmenting by object easily.
This also includes pose models (no generic keypoints yet. Just pose.) - which includes mediapipe as well.

![Full Menu](gitpics/full_menu.png)
![Common Photo](gitpics/Pose_seg_box.png)

Insightface is available for generating facial embeddings (find people in your photos)
This uses boxes from the YOLO face model to find people, and then cluster them.
A not exactly fully tested feature: "age eras" to try and resolve the same person from when they were a kid to an adult being clustered.
This also has a feature I need to better test: generating a face mesh from unconstrained photos (its kinda bad right now. it works, but not well)
and another to test: generating body shape from unconstrained photos. This needs a better dedicated model. The best option is not public.

I have also included various NR-IQA models (no reference image quality analysis).
These models typcially are built for finding only stuff like overcompressed images and not actually for the quality of the photo (when it gives you a 1* its not cause its bad, its cause its fuzzy.)

This also has a generic "VLM" mode where you can prompt with anything, and generate boxes, descriptions, tags, quality ratings, and so on.

I have build my own custom deduplication attempt that uses a heuristic model to try and improve upon how phashing (perceptual hash) and the naive "compare every pixel" approach to try and better find things like crops, rapid fire pictures, overly similar pictures (studio photos and the like) and so on. Most of the training was done on a variety of family photos, which while my sisters wedding photos definitely show the issues well, I dont want to provide here, so instead have a much worse showing of the results below. The eventual goal is the same idea on videos and audio since videos are exceedingly hard to find, and for audio I want to have the model able to pick out the same song, but all 38 different releases of it that Chicago put out on their albums without being unable to tell the difference between the same recording reencoded from flac to mp3 to ogg to wav, and back to flac.

![Dedup Comparison](gitpics/dedup_comparison.png)
![Dedup Full](gitpics/dedup_full.png)