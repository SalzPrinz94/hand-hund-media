# hand-hund-media

Öffentliche Ablage für die Instagram-Beiträge von @hand_hund_ und das Posting-Skript.

- `posts/<datum>_<format>_<name>/` enthält die fertigen Bilder bzw. das Video und `post.json` (Termin, Caption, Hashtags, Freigabe-Status).
- Ein Beitrag wird nur veröffentlicht, wenn in `post.json` `"approved": true` steht. Das setzt Claude erst nach ausdrücklichem Okay.
- `python3 post.py` zeigt alle Befehle. Der Zugangstoken steht nicht im Repository; die Cloud-Umgebung fügt ihn automatisch für graph.facebook.com ein.
- Nach dem Posten trägt das Skript Link und Zeitpunkt unter `published` ein.
