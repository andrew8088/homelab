#!/usr/bin/env python3
"""Build the provisioned dashboard from its shared sunburst function."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
DS = {'type': 'yesoreyeram-infinity-datasource', 'uid': 'homelab-disks'}


def target(url, fields):
    return dict(refId='A', datasource=DS, type='json', source='url', parser='backend', format='table',
                url=url, columns=[dict(selector=key, text=label, type=kind) for key, label, kind in fields],
                url_options=dict(method='GET', headers=[], params=[]), filters=[], root_selector='', global_query_id='')


def table(id, title, y, height, url, fields, overrides):
    return dict(id=id, title=title, type='table', datasource=DS, targets=[target(url, fields)],
                gridPos=dict(x=0, y=y, w=24, h=height), options=dict(showHeader=True, sortBy=[dict(displayName='Allocated', desc=True)]),
                fieldConfig=dict(defaults=dict(custom=dict(filterable=True)), overrides=[
                    dict(matcher=dict(id='byName', options=key), properties=[dict(id=prop, value=value)])
                    for key, prop, value in overrides]))


def dashboard():
    panels = [dict(id=1, title='Directory allocation · hourly snapshots', type='text',
                   gridPos=dict(x=0,y=0,w=24,h=3), options=dict(mode='markdown', content=
        'Up to ten directory levels, refreshed hourly. Hover for paths and sizes; click to zoom. '
        '**Shared hard-linked data is counted once at its common parent.** '
        'Small branches become Other; search all directories with Directory filter and use Table page for results. '
        'Panel full-screen view gives labels more room.'))]
    status_fields = [(k, label, kind) for k,label,kind in (
        ('drive','Drive','string'),('status','Status','string'),('capacity_bytes','Capacity','number'),
        ('used_bytes','Filesystem used','number'),('available_bytes','Available','number'),
        ('reserved_bytes','Reserved free','number'),('directory_bytes','Directory allocation','number'),
        ('unattributed_bytes','FS overhead / live-scan difference','number'),
        ('scanned_at','Scanned at','number'),('age_seconds','Age','number'),
        ('duration_seconds','Scan duration','number'),('changed_entries','Disappeared during scan','number'),('error','Details','string'))]
    status_units = [(label, 'unit', 'bytes') for _, label, _ in status_fields if label in (
        'Capacity','Filesystem used','Available','Reserved free','Directory allocation','FS overhead / live-scan difference')]
    status_units += [('Age','unit','s'), ('Scan duration','unit','s'), ('Scanned at','unit','dateTimeAsIso')]
    status = table(2,'Capacity and scan status',3,6,'/status',status_fields,status_units)
    status['transformations'] = [dict(id='organize',options=dict(indexByName={name:i for i,name in enumerate([
                                     'Drive','Status','Available','Filesystem used','Scanned at','Age','Scan duration',
                                     'Capacity','Directory allocation','Reserved free','FS overhead / live-scan difference',
                                     'Disappeared during scan','Details'])}))]
    status['options']['sortBy'] = []
    for name, width in [('Drive',95),('Status',95),('Available',120),('Filesystem used',140),('Scanned at',200),('Age',100),('Scan duration',130)]:
        status['fieldConfig']['overrides'].append(dict(matcher=dict(id='byName',options=name),properties=[dict(id='custom.width',value=width)]))
    panels.append(status)
    chart_fields = [(k,k,'number' if k in ('depth','bytes','shared_bytes','last_success','age_seconds','available_bytes','capacity_bytes') else 'string')
                    for k in ('id','parent','name','path','depth','kind','bytes','shared_bytes','status','last_success','age_seconds','available_bytes','capacity_bytes')]
    for index,drive in enumerate(('primary','backup','vault')):
        panels.append(dict(id=3+index,title=drive.title(),type='volkovlabs-echarts-panel',datasource=DS,
            gridPos=dict(x=0,y=9+index*24,w=24,h=24),targets=[target('/directories?drive='+drive+'&view=chart',chart_fields)],
            options=dict(editorMode='code',renderer='svg',map='none',getOption=(HERE/'disk-sunburst.js').read_text()),
            fieldConfig=dict(defaults={},overrides=[])))
    fields = [('path','Directory','string'),('bytes','Allocated','number'),('depth','Level','number'),
              ('kind','Type','string'),('shared_bytes','Shared at this level','number')]
    query='drive=${drive}&page=${page:percentencode}&search=${search:percentencode}'
    info=table(7,'Directory search results',81,3,'/directory-status?'+query,
               [('matching_entries','Matching entries','number'),('page','Page','number'),('pages','Pages','number'),('page_size','Rows per page','number')],[])
    info['options']['sortBy']=[]
    panels.append(info)
    detail=table(6,'Directory sizes · $drive',84,13,'/directories?'+query,fields,
                 [('Allocated','unit','bytes'),('Shared at this level','unit','bytes'),('Directory','custom.width',650)])
    detail['description']='Up to 2,000 entries per page. Directory filter searches the full index; column filters affect this page. Parent sizes include children; do not sum the table.'
    detail['transformations']=[dict(id='organize',options=dict(indexByName={name:i for i,name in enumerate(['Directory','Allocated','Level','Type','Shared at this level'])}))]
    panels.append(detail)
    return dict(uid='homelab-disks',title='Disk breakdown',tags=['homelab','storage'],schemaVersion=39,version=1,
                timezone='browser',refresh='5m',time=dict(**{'from':'now-24h','to':'now'}),panels=panels,
                templating=dict(list=[dict(name='drive',label='Table drive',type='custom',query='primary,backup,vault',
                    current=dict(text='primary',value='primary'),options=[dict(text=d,value=d,selected=d=='primary')
                        for d in ('primary','backup','vault')],includeAll=False,multi=False),
                    dict(name='search',label='Directory filter',type='textbox',query='',current=dict(text='',value=''),options=[]),
                    dict(name='page',label='Table page',type='textbox',query='1',current=dict(text='1',value='1'),options=[])]))


if __name__ == '__main__':
    (HERE/'disks.json').write_text(json.dumps(dashboard(),indent=2)+'\n')
