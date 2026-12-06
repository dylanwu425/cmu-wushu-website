Lights, DS, Action!
===================

Dancers Symposium, 4 and 5 December 2026.

The camera originals are in this folder and are gitignored; only web/ is
published. Everything in web/ was cut from them by hand on 6 Dec 2026.

Levelling
---------

Shot handheld from the audience, so every frame is a little off level. The
angle was measured twice per photo and only used where the two agreed: once
from long near-horizontal edges in the upper half of the frame (the lit back
wall and the ceiling line), and once from the same detector run over the
whole frame. A third method, following the stage apron, was thrown out -- it
locks onto dancers' shadows rather than architecture and disagreed with both.

  file           rotate by      file           rotate by
  DSCF1616        +0.43         DSCF1754        -0.96
  DSCF1617        +0.26         DSCF1780        +0.28
  DSCF1627         none         DSCF1481        -2.35
  DSCF1653        -1.25         IMG_9742         none (phone, already level)
  DSCF1708        +0.39
  DSCF1716        -0.63

Cropping
--------

16:9 at 1600px wide. The carousel takes its shape per gallery now and this one
runs wide: a stage holds its performers in a long line, and 3:2 cannot take the
whole of one without cutting the ends off it.

Each crop is set from where the performers actually are, read off the frames
by eye. Three automatic attempts were thrown out first and are worth naming so
nobody tries them again: centring on the brightness centroid pulls to the
middle of a long line and cuts both ends off it; a Sobel energy profile and a
deviation-from-blurred-background profile both report the performers as
spanning the entire 6000px frame, because the dark wings either side read the
same as a body does.

  file        performers span     file        performers span
  DSCF1627     250 .. 4750        DSCF1754     400 .. 3450
  DSCF1653     550 .. 5750        DSCF1780    1850 .. 5350
  DSCF1708     700 .. 5100        DSCF1481     300 .. 5350
  DSCF1716     600 .. 5500

The width is that span plus 3% either side, the height follows from 16:9, and
the bottom edge sits on the stage lip so the audience silhouettes stay out.
Where a frame has vertical slack left over it takes black ceiling rather than
rows of heads.

The banner pair
---------------

banner-a.jpg (DSCF1616) and banner-b.jpg (DSCF1617) are the same moment under
two lighting states, and the SCHEDULE page crossfades between them. The events
banner is banner-events.jpg, the fan solo, held still. The two scuffle files
are cut from ONE rectangle so the stage does not slide under the dissolve:

  1. both levelled by their own angle, above
  2. DSCF1617 registered onto DSCF1616 by phase correlation -- it sat about
     13px right and 8px up at full size, so the camera had barely moved
  3. one crop box, 5108 x 2270 at (350, 905), applied to both. It starts
     350px in rather than at the frame edge so the spotlit dancer sits
     further left, clear of the headline; measured on the page, the lit
     circle begins at source x558, so the window stops short of him
  3b. banner-b only: a local exposure lift on that circle, +60% falling off
     over a 482px radius with a little gamma in the shadows, so he reads at
     a glance. Centre and radius are found from the glow itself (blur hard,
     then take everything well above the wall around it -- thresholding for
     the hottest pixels alone finds a 63px hot spot and does nothing). It
     took the spotlight from 104 to 133 mean and left the rest of the frame
     at 40.9
  4. 2000 x 889 out, which is 2.25:1 and wide enough that `cover` does not
     eat the dancers on a wide screen

Checked by blending the two finished files 50/50: the wall, the floor line and
the standing figure at the left sit exactly on top of themselves, and only the
dancers ghost, which is the effect. If either file is ever recut, recut both
from the same box or the dissolve will swim.
