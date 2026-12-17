# OCR Local

Application Windows locale de reconnaissance et de classification documentaire. L’interface est une page web servie par l’EXE sur `127.0.0.1` ; aucun document n’est envoyé à un service distant. En option, un modèle vision local peut être fourni à côté de l’EXE.

## État du prototype

- Application locale avec dépôt de plusieurs fichiers, vérification/correction des résultats et exports CSV/JSON.
- Fiches de document modifiables depuis l’onglet **Types & extraction** : mots-clés, expressions d’exclusion, champs, alias, stratégies et expressions régulières. Une fiche est disponible immédiatement, sans reconstruire l’EXE.
- Premier profil **Carte d’identité française** avec les champs usuels configurés comme point de départ. Le recto et le verso peuvent être importés comme fichiers distincts.
- Exemples corrigés enregistrés uniquement après action explicite. Le fichier d’origine n’est pas stocké ; le texte OCR et les valeurs corrigées sont conservés localement pour améliorer la similarité de classement et apprendre des alias de champs.
- Exemples supprimables individuellement ou en bloc.

## Formats

- PDF avec texte incorporé ; PDF scannés via Tesseract local.
- Images PNG, JPEG, TIFF, BMP et WEBP via Tesseract local.
- DOCX, ODT, XLSX et PPTX : extraction locale du texte XML intégré.
- TXT, MD, CSV, TSV, RTF, HTML et XML.

Les anciens formats binaires Office `.doc`, les archives protégées par mot de passe, les documents endommagés et l’OCR d’images incorporées dans les documents Office ne sont pas pris en charge dans ce prototype. Limites d’import : 25 Mo et 80 pages par PDF.

## Démarrer depuis les sources

Python 3.11 ou plus récent est conseillé. PyMuPDF sert à lire et rendre les PDF ; Tesseract avec son modèle français `fra` est nécessaire pour les images et les PDF scannés.

```powershell
python -m pip install -r requirements.txt
python main.py
```

L’application ouvre le navigateur sur une adresse `http://127.0.0.1:<port>/`. Pour choisir un dossier de données explicite :

```powershell
python main.py --data-dir "D:\OCRLocalData"
```

Sans Tesseract, les PDF texte, documents bureautiques et formats texte restent traitables ; l’application signale que l’OCR image/scan est indisponible. Pour sélectionner un Tesseract déjà installé :

```powershell
$env:TESSERACT_CMD = "C:\Program Files\Tesseract-OCR\tesseract.exe"
python main.py
```

## Générer l’EXE Windows

La génération doit se faire sous Windows. `build.ps1` ne télécharge rien : il vérifie les dépendances présentes et embarque les fichiers locaux. Il faut préparer au préalable `vendor\tesseract\` avec `tesseract.exe`, ses DLL et `tessdata\fra.traineddata` (les modèles `eng` et `osd` sont facultatifs). Vous pouvez aussi définir `TESSERACT_HOME` vers cette distribution. Dans l’espace de travail livré ici, Tesseract 5.5.3 et les modèles français/anglais sont déjà placés dans `vendor\tesseract\`. Les licences tierces sont conservées à côté des binaires et modèles.

Pour construire l’EXE depuis les sources sur un poste de développement, `build-workpc.ps1` automatise éventuellement l’installation de Python/Tesseract via winget, prépare `fra.traineddata`, installe les dépendances, exécute les tests et construit l’EXE. Il télécharge aussi les poids Qwen et llama.cpp. Comme ce dépôt GitHub est privé, il faut d’abord s’authentifier et le cloner :

```powershell
gh auth login --hostname github.com --web --git-protocol https
gh repo clone dadab33/ocr
Set-Location .\ocr
.\build-workpc.ps1
```

Le script s’arrête si `OCRLocal.exe` est déjà ouvert : fermez l’application puis relancez-le. Il produit `dist\OCRLocal.exe` et le sidecar complet dans `dist\ai\`.

Pour une construction hors réseau, préparez à l’avance un dossier de wheels `wheelhouse\`, puis installez les outils depuis ce dossier local :

```powershell
python -m pip install --no-index --find-links .\wheelhouse -r requirements.txt
.\build.ps1
```

Le résultat est `dist\OCRLocal.exe`. Tesseract et l’interface sont embarqués ; l’exécution ne requiert pas Internet.

## IA vision locale optionnelle

Les poids du modèle ne sont **pas** intégrés à `OCRLocal.exe`. Vous pouvez soit distribuer le dossier `dist\ai\` à côté de l’EXE, soit cliquer sur **Télécharger et lancer l’IA** dans l’interface :

```text
dist\
  OCRLocal.exe
  ai\
    models\qwen3vl-2b\
      Qwen3VL-2B-Instruct-Q4_K_M.gguf
      mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf
    llama\
      runtime\
        llama-server.exe
        *.dll
```

Les poids Q4 GGUF proviennent de [Qwen3-VL-2B-Instruct sur Hugging Face](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF) (licence Apache-2.0) ; le moteur portable llama.cpp vient de ses [versions Windows](https://github.com/ggml-org/llama.cpp/releases). Le bouton de l’interface télécharge les fichiers manquants (environ 1,6 Go), vérifie leur taille et leur SHA-256, puis lance le modèle local. Les téléchargements interrompus peuvent être repris en cliquant de nouveau. Les fichiers sont placés à côté de l’EXE lorsque c’est possible, sinon dans le dossier utilisateur de l’application. Le modèle n’est jamais téléchargé automatiquement : `llama-server` écoute uniquement sur `127.0.0.1` et s’arrête à la fermeture. Si les fichiers du modèle sont absents ou si l’inférence échoue, l’application retombe sur Tesseract. `OCR_LOCAL_AI_DIR` permet de choisir un autre dossier `ai` pour les essais depuis les sources.

Le traitement rapide commence par Tesseract. Pour une CNI, Qwen3-VL reçoit ensuite les pages rendues à résolution adaptée au CPU et renvoie directement les champs selon un schéma JSON ; pour les autres types, il complète les champs manquants. Les dates MRZ vérifiées restent prioritaires. Les valeurs plausibles extraites par les règles sont conservées en cas de désaccord ; les fragments manifestes d’étiquettes ou de champs voisins sont écartés et peuvent être remplacés par une suggestion IA. Toute valeur IA reste à vérifier et n’est pas enregistrée comme exemple sans action explicite. Le premier démarrage peut prendre plusieurs minutes sur un CPU ancien ; l’interface l’indique pendant l’analyse. Le modèle peut encore se tromper.

Cette intégration utilise l’extraction visuelle directe de Qwen3-VL ; elle n’embarque pas de pipeline séparé de détection de mise en page. Elle améliore l’extraction des champs, mais ne garantit pas chaque carte ni chaque qualité de scan.

## Déployer sans installer Python ni Tesseract

`setup-workpc.ps1` (alias direct de `deploy-workpc.ps1`) télécharge l’EXE précompilé depuis l’URL publique de la GitHub Release et prépare à côté le sidecar Qwen3-VL et le moteur llama.cpp CPU. Il vérifie le SHA-256 de l’EXE de la Release v0.1.2 (et reste compatible avec v0.1.0 et v0.1.1), des modèles et du moteur. Il n’utilise ni winget ni Python et ne modifie ni le registre ni le `PATH` système. Tesseract et l’interface sont déjà embarqués dans l’EXE. **C’est le script à utiliser sur un PC cible sans installation.**

Télécharge l’asset `OCRLocal-deploy-scripts-public.zip` depuis la Release, décompresse-le, puis lance sur le PC cible :

```powershell
.\setup-workpc.ps1 -ReleaseTag "v0.1.2" -Destination "$env:LOCALAPPDATA\Programs\OCRLocal"
```

Le dossier déployé contient `OCRLocal.exe` et le dossier `ai\` complet ; garde-les ensemble. Si l’EXE est hébergé ailleurs, passe une URL HTTPS avec `-ExeUrl` (et éventuellement `-ExeSha256`). Les types personnalisés ne sont pas dans l’EXE : la fiche **Facture** reste dans `%LOCALAPPDATA%\OCRLocal\document_types.json` sur le PC où elle a été créée. Les exemples d’apprentissage locaux ne sont pas copiés par ce script.

## Configuration et données locales

Par défaut, les données se trouvent dans `%LOCALAPPDATA%\OCRLocal` (Windows). `OCR_LOCAL_DATA_DIR` ou `--data-dir` permet de changer ce répertoire. Les fichiers `document_types.json` et `training_examples.json` sont modifiables/sauvegardables comme des données locales ordinaires.

Les exemples d’apprentissage peuvent inclure des informations personnelles, notamment pour des pièces d’identité. Ils restent sur le disque local et sont supprimables depuis l’onglet dédié ou en effaçant le fichier `training_examples.json` après fermeture de l’application. Les documents originaux et les résultats de traitement ne sont pas persistés par le serveur.

## Comment fonctionne l’apprentissage

Le prototype combine des règles explicables (mots-clés, exclusions, expressions régulières, alias de champs), une similarité lexicale locale et, si les poids sont présents, un modèle vision local de secours. Les résultats restent à vérifier, en particulier les suggestions générées par l’IA. Les exemples corrigés ne sont enregistrés qu’après action explicite.

## Tests

```powershell
python -m unittest discover -s tests -v
```
