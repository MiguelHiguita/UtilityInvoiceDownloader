import importlib

PROVIDER_CLASSES = {
    "Aguas de Manizales": "providers.aguas_manizales:AguasManizalesProvider",
    "Bioagricola del Llano": "providers.bioagricola:BioagricolaProvider",
    "CHEC": "providers.chec:ChecProvider",
    "EMCALI": "providers.emcali:EmcaliProvider",
    "EnerBit": "providers.enerbit:EnerbitProvider",
    "Triple A": "providers.triple_a:TripleAProvider",
    "Vatia Bogota": "providers.vatia_bogota:VatiaBogotaProvider",
    "Vatia Cali": "providers.vatia_api:VatiaCaliProvider",
    "Vatia Costa": "providers.vatia_api:VatiaCostaProvider",
    "Vatia Medellin": "providers.vatia_api:VatiaMedellinProvider",
    "Veolia Bogota": "providers.veolia:VeoliaBogotaProvider",
    "Veolia Costa": "providers.veolia:VeoliaCostaProvider",
}

def get_provider(name):
    if name not in PROVIDER_CLASSES:
        raise KeyError(f"Proveedor desconocido: {name}")
    module_name, class_name = PROVIDER_CLASSES[name].split(":")
    return getattr(importlib.import_module(module_name), class_name)
