# Coût de l'eau dans le tableau Énergie

Une statistique externe distincte est créée pour l'année courante :
`suez_enhanced:3197811457_cost_2026` (adapter le compteur et l'année).
Son nom visible est `SUEZ estimated water cost 3197811457 (2026)`.

Dans la source d'eau du tableau Énergie, conserver la statistique de volume,
choisir « Use an entity tracking the total costs », puis sélectionner cette
statistique de coût. Elle apparaît après une actualisation réussie et
l'enregistrement Recorder. Le capteur de résumé annuel existant reste inchangé.

Les coûts sont estimés à partir des volumes journaliers confirmés et du tarif
au m³ configuré, avec application des dates d'effet de l'historique tarifaire.
Ils ne comprennent pas l'abonnement. Aucun tarif n'est déduit d'une facture.
Les volumes Recorder sont prioritaires sur les relevés récents de l'API.

L'import commence au 1er janvier, inclut un point initial à zéro, respecte la
limite J-2 et s'arrête au premier jour manquant. Si le 1er janvier manque,
aucune série n'est créée. Les points sont datés au minuit suivant le jour de
consommation, selon la convention des volumes de cette intégration.
Une actualisation recalcule le préfixe complet : une correction de tarif ou de
volume ne cumule pas deux fois les mêmes journées.

Chaque année possède sa propre série, sans remise à zéro dans une série
existante. En janvier, sélectionner la nouvelle statistique de coût dans
Énergie pour la nouvelle année. Les séries précédentes restent dans Recorder.
Cette version importe l'année courante, pas les années précédentes.

Validation : tests de calcul (tarifs, cumul initial, trous, limite de date,
changement d'heure et répétition). La visibilité dans le sélecteur et les
écritures Recorder doivent encore être vérifiées sur une instance HA.
